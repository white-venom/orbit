"""The control job runner (app/jobs.py) with the fake MeshCentral: states, waiting for offline PCs, expiry,
cancel, one-time tokens, and what happens when MeshCentral is unreachable."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs
from app.jobs import Handler, JobContext, TargetOutcome, create_job, finish_target, target_by_token
from app.mesh import FakeMesh, MeshNodeInfo, MeshUnavailableError
from app.mesh.sync import sync_nodes
from app.models import ControlJob, ControlJobTarget, Device, MeshNode
from app.timeutil import utcnow

KIND = "test.echo"


@pytest.fixture
def echo_handler() -> Iterator[list[JobContext]]:
    seen: list[JobContext] = []

    def run(ctx: JobContext) -> TargetOutcome:
        seen.append(ctx)
        result = ctx.mesh.run_command(ctx.node_id, "Write-Output hello")
        return TargetOutcome("ok" if result.ok else "failed", output=result.output, exit_code=result.exit_code)

    jobs.register(KIND, Handler(run=run))
    yield seen
    jobs.HANDLERS.pop(KIND, None)


def _setup(client: TestClient, online: dict[str, bool]) -> tuple[FakeMesh, list[Device]]:
    """Gives three approved demo devices a MeshCentral node; `online` by node id."""
    app = client.app
    mesh = FakeMesh()
    app.state.mesh = mesh  # type: ignore[attr-defined]
    app.state.jobs.mesh = mesh  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        devices = list(
            db.scalars(
                select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id).limit(3)
            )
        )
        for i, d in enumerate(devices):
            d.mesh_node_id = f"node//test{i}"
            mesh.nodes[d.mesh_node_id] = MeshNodeInfo(
                node_id=d.mesh_node_id, name=d.hostname, online=online.get(d.mesh_node_id, True)
            )
        db.commit()
        sync_nodes(db, mesh)
        for d in devices:
            db.refresh(d)
            db.expunge(d)
    return mesh, devices


def test_runs_online_devices_and_waits_for_offline_ones(admin: TestClient, echo_handler: list[JobContext]) -> None:
    mesh, devices = _setup(admin, {"node//test1": False})
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = create_job(db, kind=KIND, title="Echo", devices=[db.get(Device, d.id) for d in devices], user=None)
        job_id = job.id
    assert app.state.jobs.run_due(wait_for_results=True) == 2  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        states = {t.device_id: t.status for t in db.scalars(select(ControlJobTarget))}
        assert states == {devices[0].id: "ok", devices[1].id: "waiting", devices[2].id: "ok"}
        assert db.get(ControlJob, job_id).status == "running"  # type: ignore[union-attr]
    # The PC comes online: the next round runs it and the job is done.
    mesh.nodes["node//test1"].online = True
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        sync_nodes(db, mesh)
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ControlJob, job_id)
        assert job is not None and job.status == "done" and job.finished_at is not None
        assert {t.status for t in job.targets} == {"ok"}
        assert all(t.output and "(demo) ran" in t.output for t in job.targets)
    assert len(mesh.calls_of("run_command")) == 3


def test_refused_devices_expiry_and_cancel(admin: TestClient, echo_handler: list[JobContext]) -> None:
    _, devices = _setup(admin, {"node//test0": False, "node//test1": False})
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = [db.get(Device, d.id) for d in devices]
        refused = {devices[2].id: "Users are logged in"}
        expired = create_job(db, kind=KIND, title="A", devices=rows[:1], user=None, expires_in=timedelta(seconds=-1))
        cancelled = create_job(db, kind=KIND, title="B", devices=rows[1:], user=None, refused=refused)
        expired_id, cancelled_id = expired.id, cancelled.id
        assert {t.status for t in cancelled.targets} == {"queued", "refused"}
        jobs.cancel_job(db, cancelled)
        db.commit()
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.get(ControlJob, expired_id)
        c = db.get(ControlJob, cancelled_id)
        assert e is not None and c is not None
        assert [t.status for t in e.targets] == ["expired"] and e.status == "done"
        assert sorted(t.status for t in c.targets) == ["cancelled", "refused"] and c.status == "cancelled"
        refused_row = next(t for t in c.targets if t.status == "refused")
        assert refused_row.reason == "Users are logged in"


def test_device_without_mesh_link_fails_with_a_reason(admin: TestClient, echo_handler: list[JobContext]) -> None:
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.state == "approved", Device.mesh_node_id.is_(None)))
        assert d is not None
        job = create_job(db, kind=KIND, title="Echo", devices=[d], user=None)
        job_id = job.id
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        t = db.get(ControlJob, job_id).targets[0]  # type: ignore[union-attr]
        assert t.status == "failed" and t.reason == jobs.NO_LINK


def test_one_time_token_and_finish_from_outside(admin: TestClient) -> None:
    tokens: list[str] = []

    def run(ctx: JobContext) -> TargetOutcome:
        assert ctx.token
        tokens.append(ctx.token)
        return TargetOutcome("running")  # the PC answers later (e.g. an upload)

    jobs.register("test.upload", Handler(run=run, needs_token=True, timeout_seconds=60))
    try:
        _, devices = _setup(admin, {})
        app = admin.app
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            job = create_job(db, kind="test.upload", title="Up", devices=[db.get(Device, devices[0].id)], user=None)
            job_id = job.id
        app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            assert target_by_token(db, "wrong", ["test.upload"]) is None
            assert target_by_token(db, tokens[0], ["other.kind"]) is None
            t = target_by_token(db, tokens[0], ["test.upload"])
            assert t is not None and t.status == "running"
            finish_target(db, t, "ok", output="uploaded")
            db.commit()
            assert target_by_token(db, tokens[0], ["test.upload"]) is None  # works once
            assert db.get(ControlJob, job_id).status == "done"  # type: ignore[union-attr]
    finally:
        jobs.HANDLERS.pop("test.upload", None)


def test_running_target_times_out(admin: TestClient) -> None:
    jobs.register("test.slow", Handler(run=lambda ctx: TargetOutcome("running"), timeout_seconds=60))
    try:
        _, devices = _setup(admin, {})
        app = admin.app
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            job = create_job(db, kind="test.slow", title="Slow", devices=[db.get(Device, devices[0].id)], user=None)
            job_id = job.id
        app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            t = db.get(ControlJob, job_id).targets[0]  # type: ignore[union-attr]
            t.started_at = utcnow() - timedelta(minutes=5)
            db.commit()
        app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            t = db.get(ControlJob, job_id).targets[0]  # type: ignore[union-attr]
            assert t.status == "failed" and t.reason == jobs.TIMED_OUT
    finally:
        jobs.HANDLERS.pop("test.slow", None)


def test_meshcentral_unreachable_retries_then_fails(admin: TestClient) -> None:
    def run(ctx: JobContext) -> TargetOutcome:
        raise MeshUnavailableError("MeshCentral can't be reached")

    jobs.register("test.down", Handler(run=run))
    try:
        _, devices = _setup(admin, {})
        app = admin.app
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            job = create_job(db, kind="test.down", title="Down", devices=[db.get(Device, devices[0].id)], user=None)
            job_id = job.id
        for _ in range(jobs.MAX_MESH_RETRIES):
            app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            t = db.get(ControlJob, job_id).targets[0]  # type: ignore[union-attr]
            assert t.status == "failed" and t.attempts == jobs.MAX_MESH_RETRIES
            assert t.reason == "MeshCentral can't be reached"
    finally:
        jobs.HANDLERS.pop("test.down", None)


def test_job_is_settled_when_its_devices_finished_elsewhere(admin: TestClient, echo_handler: list[JobContext]) -> None:
    """Two devices finishing at the same moment (or an upload finishing one) could leave the job "running" with
    nothing open: each round settles open jobs again."""
    _, devices = _setup(admin, {})
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = create_job(db, kind=KIND, title="Echo", devices=[db.get(Device, d.id) for d in devices[:2]], user=None)
        job_id = job.id
        for t in job.targets:  # both finished, but the job was never settled
            t.status, t.finished_at = "ok", utcnow()
        job.status = "running"
        db.commit()
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ControlJob, job_id)
        assert job is not None and job.status == "done" and job.finished_at is not None


def test_parallel_results_end_the_job(admin: TestClient) -> None:
    """Many devices finishing in parallel threads: the job still ends "done"."""
    jobs.register("test.fast", Handler(run=lambda ctx: TargetOutcome("ok", output="fine")))
    try:
        _, devices = _setup(admin, {})
        app = admin.app
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            job = create_job(
                db, kind="test.fast", title="Fast", devices=[db.get(Device, d.id) for d in devices], user=None
            )
            job_id = job.id
        app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
        with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            job = db.get(ControlJob, job_id)
            assert job is not None and {t.status for t in job.targets} == {"ok"} and job.status == "done"
    finally:
        jobs.HANDLERS.pop("test.fast", None)


def test_mesh_sync_marks_missing_nodes_offline(admin: TestClient) -> None:
    mesh, _ = _setup(admin, {})
    mesh.nodes.pop("node//test2")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert sync_nodes(db, mesh) == 2
        row = db.scalar(select(MeshNode).where(MeshNode.node_id == "node//test2"))
        assert row is not None and row.online is False
