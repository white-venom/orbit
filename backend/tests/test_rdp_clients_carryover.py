"""RDP-connected PCs: the room carries over to the agent device on Pending, "last seen" follows open sessions,
links to a merged record lead to its agent device, and the "Seen as an RDP client" note ends with approval."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings, room_id
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_rdp_clients import ExtraSessionsProvider

from app.db import make_sessionmaker
from app.main import create_app
from app.models import Device, Event, RdpSession
from app.providers.base import LiveSession
from app.rdp_clients import PENDING_NOTE
from app.timeutil import parse_ts, utcnow


class FreezableProvider(ExtraSessionsProvider):
    """`frozen = True`: the RDP servers send no fresh session data (open sessions stay open, not updated)."""

    frozen = False

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        return {} if self.frozen else super().sessions(servers)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[TestClient, FreezableProvider, Any]]:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        provider = FreezableProvider()
        app.state.provider = provider
        assert login(c).status_code == 200
        yield c, provider, make_sessionmaker(app.state.engine)


def _rdp_record(factory: Any, name: str) -> int:
    with factory() as db:
        d = db.scalar(select(Device).where(Device.hostname == name, Device.discovered_by == "rdp"))
        assert d is not None
        return int(d.id)


def _add_agent(factory: Any, name: str, key: str, state: str = "pending") -> int:
    with factory() as db:
        d = Device(device_key=key, serial=key, hostname=name, type="pc", state=state, discovered_by="agent")
        db.add(d)
        db.commit()
        return int(d.id)


def _pending(c: TestClient) -> dict[int, dict[str, Any]]:
    return {d["id"]: d for d in c.get("/api/devices/pending").json()["items"]}


# ---------------------------------------------------------------------------------------------- room carry-over


def test_room_of_a_placed_rdp_record_is_suggested_on_pending(env: tuple[TestClient, FreezableProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("ACCTS-PC7", "10.99.1.77", "active")]  # no naming rule: waits under Pending
    c.get("/api/rdp/sessions")
    rdp_id = _rdp_record(factory, "ACCTS-PC7")
    target = room_id(c, "HO", "R1")
    r = c.post(f"/api/devices/{rdp_id}/approve", json={"room_id": target})
    assert r.status_code == 200, r.text
    room = r.json()

    # The agent is installed on that PC: a new pending device with the same name (other case).
    agent_id = _add_agent(factory, "accts-pc7", "BIOS-ACCTS-7")
    c.get("/api/rdp/sessions")  # the live refresh merges the RDP-only record into it
    with factory() as db:
        old = db.get(Device, rdp_id)
        assert old is not None and old.state == "retired" and old.room_id == target

    item = _pending(c)[agent_id]
    assert item["state"] == "pending" and item["room_id"] is None  # still a manual approval
    assert item["suggested_room_id"] == target
    assert item["placement_note"] == f"Was in {room['branch_name']} → {room['room_name']} as an RDP-connected PC"

    # Approving it (the Pending page pre-selects the suggested room) puts it there; the suggestion ends.
    body = {"ids": [agent_id], "room_id": target, "use_naming_rule": False}
    assert c.post("/api/devices/approve-bulk", json=body).json()["approved"] == 1
    detail = c.get(f"/api/devices/{agent_id}").json()
    assert detail["room_id"] == target and detail["suggested_room_id"] is None
    assert detail["placement_note"] is None
    rows = c.get(f"/api/devices/{agent_id}").json()["session_history"] + detail["sessions"]
    assert rows and all(s["client_device_id"] == agent_id for s in rows)  # RDP history moved with it


def test_no_suggestion_without_a_room_or_for_approved_devices(env: tuple[TestClient, FreezableProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("RECEPTION-PC", "10.99.9.5", "active"), ("STORE-PC", "10.99.9.6", "active")]
    c.get("/api/rdp/sessions")
    # RECEPTION-PC stays pending (no room); STORE-PC gets a room, but its agent device is approved already.
    store_id = _rdp_record(factory, "STORE-PC")
    assert c.post(f"/api/devices/{store_id}/approve", json={"room_id": room_id(c, "HO", "R1")}).status_code == 200
    reception_agent = _add_agent(factory, "RECEPTION-PC", "BIOS-RECEPTION")
    store_agent = _add_agent(factory, "STORE-PC", "BIOS-STORE", state="approved")
    c.get("/api/rdp/sessions")

    item = _pending(c)[reception_agent]
    assert item["suggested_room_id"] is None and item["placement_note"] is None
    assert store_agent not in _pending(c)
    assert c.get(f"/api/devices/{store_agent}").json()["suggested_room_id"] is None


# ---------------------------------------------------------------------------------------------- last seen


def test_last_seen_follows_open_sessions(env: tuple[TestClient, FreezableProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("LONG-SESSION-PC", "10.99.4.40", "active")]
    c.get("/api/rdp/sessions")
    dev_id = _rdp_record(factory, "LONG-SESSION-PC")

    # The record was made two days ago and the session is still open (the old bug: "Last seen 2d ago").
    two_days = utcnow() - timedelta(days=2)
    with factory() as db:
        d = db.get(Device, dev_id)
        assert d is not None
        d.last_seen_at = two_days
        db.commit()
    c.get("/api/rdp/sessions")  # fresh session data: seen now
    seen = parse_ts(c.get(f"/api/devices/{dev_id}").json()["last_seen_at"])
    assert seen is not None and utcnow() - seen < timedelta(minutes=1)

    # The servers stop sending data; the session stays open. Last seen = its latest update, stored too.
    provider.frozen = True
    updated = utcnow() - timedelta(minutes=7)
    with factory() as db:
        d = db.get(Device, dev_id)
        assert d is not None
        d.last_seen_at = two_days
        s = db.scalar(select(RdpSession).where(RdpSession.client_device_id == dev_id, RdpSession.ended_at.is_(None)))
        assert s is not None
        s.updated_at = updated
        db.commit()
    c.get("/api/rdp/sessions")
    body = c.get(f"/api/devices/{dev_id}").json()
    assert body["online"] == "online" and parse_ts(body["last_seen_at"]) == updated
    listed = _pending(c)  # a new RDP-connected PC without a naming-rule match waits under Pending
    assert parse_ts(listed[dev_id]["last_seen_at"]) == updated
    with factory() as db:
        d = db.get(Device, dev_id)
        assert d is not None and d.last_seen_at == updated

    # Never backwards: a newer stored value wins over an older session update.
    newer = utcnow() - timedelta(minutes=1)
    with factory() as db:
        d = db.get(Device, dev_id)
        assert d is not None
        d.last_seen_at = newer
        db.commit()
    c.get("/api/rdp/sessions")
    assert parse_ts(c.get(f"/api/devices/{dev_id}").json()["last_seen_at"]) == newer


# ---------------------------------------------------------------------------------------------- merged records


def test_links_to_a_merged_record_lead_to_its_agent_device(env: tuple[TestClient, FreezableProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("MERGE-PC1", "10.99.5.1", "active")]
    c.get("/api/rdp/sessions")
    rdp_id = _rdp_record(factory, "MERGE-PC1")
    agent_id = _add_agent(factory, "MERGE-PC1", "BIOS-MERGE-1")
    c.get("/api/rdp/sessions")  # merged: the record is retired, superseded_by = the agent device

    events = [e for e in c.get("/api/overview").json()["recent_events"] if "MERGE-PC1" in e["title"]]
    assert events and all(e["device_id"] == agent_id for e in events)
    with factory() as db:  # the stored event still points at the old record; only the link follows
        stored = db.scalar(select(Event).where(Event.kind == "new_device", Event.title.contains("MERGE-PC1")))
        assert stored is not None and stored.device_id == rdp_id

    old = c.get(f"/api/devices/{rdp_id}").json()
    assert old["state"] == "retired" and old["retired_at"] is not None
    assert old["replaced_by"] == {"id": agent_id, "hostname": "MERGE-PC1", "discovered_by": "agent"}
    fresh = c.get(f"/api/devices/{agent_id}").json()
    assert fresh["retired_at"] is None and fresh["replaced_by"] is None

    # Retired by an admin (not merged): a date, no replacement.
    provider.extra = [("GONE-PC", "10.99.5.2", "active")]
    c.get("/api/rdp/sessions")
    gone_id = _rdp_record(factory, "GONE-PC")
    assert c.delete(f"/api/devices/{gone_id}").status_code == 204
    gone = c.get(f"/api/devices/{gone_id}").json()
    assert gone["retired_at"] is not None and gone["replaced_by"] is None


def test_seen_as_rdp_client_note_ends_with_approval(env: tuple[TestClient, FreezableProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("NOTES-PC1", "10.99.6.1", "active"), ("NOTES-PC2", "10.99.6.2", "active")]
    c.get("/api/rdp/sessions")
    one, two = _rdp_record(factory, "NOTES-PC1"), _rdp_record(factory, "NOTES-PC2")
    before = c.get(f"/api/devices/{one}").json()
    assert before["state"] == "pending" and before["notes"]  # "Seen as an RDP client" or "… choose a room"

    target = room_id(c, "HO", "R1")
    assert c.post(f"/api/devices/{one}/approve", json={"room_id": target}).status_code == 200
    assert c.get(f"/api/devices/{one}").json()["notes"] is None
    body = {"ids": [two], "room_id": target, "use_naming_rule": False}
    assert c.post("/api/devices/approve-bulk", json=body).json()["approved"] == 1
    assert c.get(f"/api/devices/{two}").json()["notes"] is None

    # Placed before this rule existed (the note stayed): the live refresh clears it. An admin's own note stays.
    with factory() as db:
        d1, d2 = db.get(Device, one), db.get(Device, two)
        assert d1 is not None and d2 is not None
        d1.notes = PENDING_NOTE
        d2.notes = "Reception desk, front office"
        db.commit()
    c.get("/api/rdp/sessions")
    assert c.get(f"/api/devices/{one}").json()["notes"] is None
    assert c.get(f"/api/devices/{two}").json()["notes"] == "Reception desk, front office"
