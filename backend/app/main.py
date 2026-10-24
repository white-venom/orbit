"""Orbit FastAPI application."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker

from . import __version__, policy_signing, server_errors
from .agent_auto import auto_update_loop
from .agent_updates import RateLimiter
from .agent_updates import seed_demo as seed_demo_agent_updates
from .bootstrap import ensure_admin, warn_insecure
from .clipboard import clipboard_loop
from .config import Settings, get_settings
from .data_usage import usage_loop
from .db import Base, make_engine, make_sessionmaker, run_migrations
from .device_categories import ensure_defaults as ensure_device_categories
from .device_categories import seed_demo as seed_demo_categories
from .discovery import build_runner, discovery_loop
from .door import DoorRuntime, door_loop
from .errors import install_error_handlers
from .jobs import JobRunner, jobs_loop
from .live import LiveState, live_loop
from .live_events import install as install_live_events
from .mesh import build_mesh
from .mesh.sync import mesh_sync_loop
from .middleware import ApiHardeningMiddleware
from .monitoring_autofix import autofix_loop
from .pc_data import pc_data_loop
from .power import schedule_loop
from .providers import build_provider
from .remote import mark_started as remote_mark_started
from .restrictions import ensure_defaults as ensure_restriction_profiles
from .restrictions import policy_loop
from .retention import retention_loop
from .routers import (
    agent_installer,
    agent_push,
    agent_updates,
    audit,
    auth,
    compliance,
    devices,
    disk_health,
    firewalls,
    fleet_security,
    health,
    install_codes,
    jobs,
    layout,
    lines,
    messages,
    networks,
    overview,
    pc_data,
    power,
    rdp,
    remote,
    reports,
    restrictions,
    screenshots,
    scripts,
    setup,
    software,
    tree,
    updates,
    usage,
    users,
)
from . import agent_uninstall
from .routers import agent_watchdog as agent_watchdog_routes
from .routers import alerts as alert_routes
from .routers import clipboard as clipboard_routes
from .routers import dashboard_ready as dashboard_ready_routes
from .routers import device_categories as device_category_routes
from .routers import device_map as device_map_routes
from .routers import antivirus as antivirus_routes
from .routers import discovery as discovery_routes
from .routers import door as door_routes
from .routers import duplicates as duplicate_routes
from .routers import exports as export_routes
from .routers import helper_repair as helper_repair_routes
from .routers import live as live_routes
from .routers import logons as logons_routes
from .routers import placement as placement_routes
from .routers import ping as ping_routes
from .routers import restart_services as restart_services_routes
from .routers import restriction_requests as restriction_request_routes
from .routers import retention as retention_routes
from .routers import server_errors as server_error_routes
from .routers import signing as signing_routes
from .routers import update_now as update_now_routes
from .routers import update_hold as update_hold_routes
from .routers import update_to_latest as update_to_latest_routes
from .secret_rekey import rekey_secrets
from .security import LoginLimiter, SecretBox, TotpReplayGuard
from .totp_secrets import encrypt_plain_secrets as encrypt_plain_totp_secrets
from .windows_updates import restart_followup_loop

log = logging.getLogger("orbit")

LIVE_STOP_SECONDS = 20  # shutdown waits this long for a background live refresh to finish


async def _zabbix_sync_loop(app: FastAPI) -> None:
    from .providers.zabbix import ZabbixError, ZabbixProvider, sync_hosts

    provider = app.state.provider
    settings: Settings = app.state.settings
    factory: sessionmaker[Session] = app.state.sessionmaker
    if not isinstance(provider, ZabbixProvider):
        return

    def run_once() -> None:
        started = time.monotonic()
        with factory() as db:
            result = sync_hosts(db, provider.client)
            # The run time shows whether the interval (zabbix_sync_seconds) still fits the office's size.
            log.info(
                "zabbix sync: %s created, %s updated, %s back from retired in %.1f s",
                result.created,
                result.updated,
                result.revived,
                time.monotonic() - started,
            )

    while True:
        try:
            await asyncio.to_thread(run_once)
        except ZabbixError as exc:
            log.warning("zabbix sync failed: %s", exc)
        except Exception:
            log.exception("zabbix sync crashed")
        await asyncio.sleep(max(30, settings.zabbix_sync_seconds))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=logging.INFO)
        if settings.auto_migrate:
            run_migrations(settings.database_url)
        else:
            Base.metadata.create_all(app.state.engine)
        warn_insecure(settings)
        try:
            policy_signing.ensure_key(settings.policy_key_dir)  # the restriction policy's signing key (first start)
        except OSError:
            log.exception("Policy signing key: cannot read or create it in %s", settings.policy_key_dir)
        with app.state.sessionmaker() as db:
            ensure_admin(db, settings)
            try:
                encrypt_plain_totp_secrets(db, app.state.secret_box)  # 2-step secrets from older versions
            except Exception:
                db.rollback()
                log.exception("2-step secrets: could not encrypt the plain values")
            try:
                rekey_secrets(db, app.state.secret_box)  # secrets from before ORBIT_ENCRYPTION_KEY was set
            except Exception:
                db.rollback()
                log.exception("Stored secrets: could not lock them with the current encryption key")
            # Phase 3: the example restriction profiles on the first start, every setting report only.
            ensure_restriction_profiles(db)
            # Device categories (Trading, Accounts, IT...) on the first start of a database made without migrations;
            # the built-in "Trading" on every start.
            ensure_device_categories(db)
            if settings.data_source == "demo" and settings.auto_seed:
                from .seed import is_empty, seed_demo

                if is_empty(db):
                    log.info("Empty database: seeding demo data")
                    seed_demo(db)
                    seed_demo_categories(db)
                    server_errors.seed_demo(db)  # Admin > Server errors (request 149)
                seed_demo_agent_updates(db)
        task = usage_task = live_task = None
        live_stop = asyncio.Event()
        if settings.data_source == "zabbix":
            task = asyncio.create_task(_zabbix_sync_loop(app))
            usage_task = asyncio.create_task(usage_loop(app))  # data used per card (Zabbix) and per site (syslog)
            # Online/offline events, RDP sessions and logons also when nobody has the dashboard open.
            live_task = asyncio.create_task(
                live_loop(app.state.sessionmaker, app.state.provider, app.state.live_state, live_stop)
            )
        disc_task = asyncio.create_task(discovery_loop(app.state.discovery)) if settings.discovery_enabled else None
        # The outside door (request 71): its CA, Caddy's door logs, automatic blocks and revokes, its alerts.
        door_stop = asyncio.Event()
        door_task = (
            asyncio.create_task(door_loop(app.state.sessionmaker, app.state.door, door_stop))
            if settings.door_loop
            else None
        )
        # Phase 2 control: MeshCentral device list, control jobs, power schedules (demo mode too, with the fake
        # MeshCentral, so the dashboard shows real-looking results). Tests start them only when they ask for it.
        control_stop = asyncio.Event()
        control_tasks: list[asyncio.Task[None]] = []
        if settings.control_loops:
            factory = app.state.sessionmaker
            remote_mark_started()  # O78: "checking remote control…" until MeshCentral's list is read again
            control_tasks = [
                asyncio.create_task(mesh_sync_loop(factory, app.state.mesh, settings.mesh_sync_seconds, control_stop)),
                asyncio.create_task(jobs_loop(app.state.jobs, settings.jobs_seconds, control_stop)),
                asyncio.create_task(
                    schedule_loop(factory, app.state.jobs, settings, control_stop, provider=app.state.provider)
                ),
                # Windows updates with "restart after install": the restart goes through the power rules.
                asyncio.create_task(restart_followup_loop(factory, app.state.provider, control_stop)),
                # Data kept: old history is deleted once a night (01:30 IST), in small batches.
                asyncio.create_task(retention_loop(factory, control_stop)),
                # Automatic agent updates: stages, soak times, pauses (app/agent_auto.py), every minute.
                asyncio.create_task(auto_update_loop(factory, settings, control_stop)),
                # Request 140: "Online, monitoring agent missing" gets "Restart Orbit services" by itself.
                asyncio.create_task(autofix_loop(factory, app.state.mesh, control_stop, settings=settings)),
            ]
            if settings.data_source == "zabbix":
                # Work hours, app usage and PC events from agent 0.2.4 (demo mode seeds them instead).
                control_tasks.append(
                    asyncio.create_task(pc_data_loop(factory, app.state.provider, settings, control_stop))
                )
                # Phase 3: restriction states from agent 0.3.0's orbit.policy (demo mode seeds them instead).
                control_tasks.append(
                    asyncio.create_task(policy_loop(factory, app.state.provider, settings, control_stop))
                )
                # The copy-paste report: the tray's copy records from orbit.clipboard (every minute).
                control_tasks.append(
                    asyncio.create_task(clipboard_loop(factory, app.state.provider, settings, control_stop))
                )
        try:
            yield
        finally:
            live_stop.set()
            control_stop.set()
            door_stop.set()
            if door_task:
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(door_task, timeout=LIVE_STOP_SECONDS)
            if live_task:
                # Let a refresh in progress finish (its DB session closes before the engine goes away).
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(live_task, timeout=LIVE_STOP_SECONDS)
            for ct in control_tasks:
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(ct, timeout=LIVE_STOP_SECONDS)
            app.state.jobs.shutdown()
            for t in (task, usage_task, disc_task):
                if t:
                    t.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await t
            app.state.engine.dispose()

    app = FastAPI(
        title="Orbit API",
        version=__version__,
        lifespan=lifespan,
        # The interactive API docs are for development; prod doesn't publish the schema.
        docs_url="/api/docs" if settings.env != "prod" else None,
        openapi_url="/api/openapi.json" if settings.env != "prod" else None,
        redoc_url=None,
    )
    engine = make_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.provider = build_provider(settings)
    app.state.login_limiter = LoginLimiter()
    app.state.totp_guard = TotpReplayGuard()
    app.state.secret_box = SecretBox(settings.fernet_keys)
    app.state.live_state = LiveState(settings.refresh_seconds)
    app.state.discovery = build_runner(settings, app.state.sessionmaker, app.state.provider)
    app.state.agent_limiter = RateLimiter()
    app.state.mesh = build_mesh(settings, app.state.sessionmaker)
    app.state.jobs = JobRunner(app.state.sessionmaker, app.state.mesh, settings)
    app.state.door = DoorRuntime(settings)  # the outside door's CA, open tunnels, failure windows (app/door.py)
    # Request 149: API and background errors kept in the database (Admin > Server errors); written by a background
    # thread when the loops run, else when the page lists them.
    server_errors.install(app.state.sessionmaker, background=settings.control_loops)

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Content-Type"],
        )
    app.add_middleware(ApiHardeningMiddleware, allowed_origins=settings.allowed_origin_list)
    install_error_handlers(app)
    for r in (health, auth, users, overview, tree, layout, devices, rdp, lines, firewalls, networks, audit):
        app.include_router(r.router, prefix="/api")
    app.include_router(fleet_security.router, prefix="/api")
    app.include_router(antivirus_routes.router, prefix="/api")
    app.include_router(discovery_routes.router, prefix="/api")
    app.include_router(logons_routes.router, prefix="/api")
    app.include_router(duplicate_routes.router, prefix="/api")
    app.include_router(update_now_routes.router, prefix="/api")
    app.include_router(update_to_latest_routes.router, prefix="/api")
    app.include_router(update_hold_routes.router, prefix="/api")
    app.include_router(restart_services_routes.router, prefix="/api")
    app.include_router(ping_routes.router, prefix="/api")
    app.include_router(dashboard_ready_routes.router, prefix="/api")
    # Repair PC Helper (request 142; importing it registers the job handler).
    app.include_router(helper_repair_routes.router, prefix="/api")
    app.include_router(helper_repair_routes.agent_router, prefix="/api")
    app.include_router(device_map_routes.router, prefix="/api")
    app.include_router(agent_updates.agent_router, prefix="/api")
    app.include_router(agent_updates.router, prefix="/api")
    # T12: the PCs' watchdog reports (an Orbit service stopped or disabled, the PC Helper ended again and again).
    app.include_router(agent_watchdog_routes.agent_router, prefix="/api")
    # Request 147: Orbit's uninstaller on the PC (check / report) and the uninstall code and setting.
    app.include_router(agent_uninstall.agent_router, prefix="/api")
    app.include_router(agent_uninstall.router, prefix="/api")
    app.include_router(agent_installer.router, prefix="/api")
    # Install Orbit on a PC by its IP, through a relay PC (importing agent_push registers the job handler).
    app.include_router(agent_push.router, prefix="/api")
    app.include_router(agent_push.agent_router, prefix="/api")
    app.include_router(usage.router, prefix="/api")
    # Phase 2 control
    for r in (remote, power, jobs, scripts, software, screenshots, disk_health):
        app.include_router(r.router, prefix="/api")
    # Phase 2b: Orbit Setup, PC data from agent 0.2.4, reports, messages and Windows updates
    for r in (setup, install_codes, pc_data, reports, compliance, messages, updates):
        app.include_router(r.router, prefix="/api")
    # Phase 3: restrictions (the agent's GET /api/agent/policy and the dashboard API)
    app.include_router(restrictions.agent_router, prefix="/api")
    app.include_router(restrictions.router, prefix="/api")
    # Phase 3: "Ask IT for USB access" (the tray's /api/agent/usb-requests, Restrictions -> Requests)
    app.include_router(restriction_request_routes.agent_router, prefix="/api")
    app.include_router(restriction_request_routes.router, prefix="/api")
    # Settings > Data kept (how long history is kept)
    app.include_router(retention_routes.router, prefix="/api")
    app.include_router(server_error_routes.router, prefix="/api")  # Admin > Server errors (request 149)
    app.include_router(clipboard_routes.router, prefix="/api")  # Reports > Copy-paste
    app.include_router(alert_routes.router, prefix="/api")  # the Alerts tab
    app.include_router(placement_routes.router, prefix="/api")  # PCs in the wrong room / role, room IP ranges
    # Admin > Categories: what each PC is used for (Trading, Accounts, IT...)
    app.include_router(device_category_routes.router, prefix="/api")
    # PDF exports: the firm's name for the title and the audit entry of each saved PDF (T9).
    app.include_router(export_routes.router, prefix="/api")
    # Instant updates: the dashboard's event stream and the PCs' pushes (docs/live-updates.md).
    install_live_events()
    app.include_router(live_routes.router, prefix="/api")
    app.include_router(live_routes.agent_router, prefix="/api")
    # The outside door (request 71): PCs' certificates and tunnels, the door guard, the Firewalls page panel, Revoke.
    app.include_router(door_routes.router, prefix="/api")
    # Request 138: Agent updates > Signing, and the Orbit Signer on the host PC (never through the outside door).
    app.include_router(signing_routes.router, prefix="/api")
    app.include_router(signing_routes.signer_router, prefix="/api")
    return app


app = create_app()
