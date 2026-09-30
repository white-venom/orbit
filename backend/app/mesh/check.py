"""Read-only check of Orbit's MeshCentral link (infra/host/Test-OrbitMeshLink.ps1 runs it in the backend container):

    python -m app.mesh.check

It logs in to MeshCentral with the backend's own settings and asks for the device list, like the sync does. It prints
"KEY: value" lines with counts only: never the key, a login cookie or device names. Exit code 0 when Orbit can log
in and read the device list, else 1. It works in demo mode too (it always uses the real client).
"""

from __future__ import annotations

import sys

from sqlalchemy import func, select

from ..config import get_settings
from .client import MeshClient, mesh_user_id, parse_token_key


def main() -> int:
    settings = get_settings()
    print(f"DATA_SOURCE: {settings.data_source}")
    print(f"MESH_URL: {settings.mesh_url}")
    print(f"MESH_USER: {mesh_user_id(settings.mesh_user)}")
    try:
        key = parse_token_key(settings.mesh_token_key)
        print(f"TOKEN_KEY: set ({len(key) * 2} hex characters)")
    except ValueError as exc:
        print(f"TOKEN_KEY: {exc}")
        print("RESULT: PROBLEM - no login token key (run the bootstrap again)")
        return 1

    client = MeshClient(settings)
    status = client.status()
    print(f"REACHABLE: {'yes' if status.reachable else 'no'}")
    print(f"MESSAGE: {status.message}")
    print(f"GROUPS_WANTED: {status.extra.get('groups', '')}")
    print(f"GROUPS_FOUND: {status.extra.get('groups_found', '') or '(none)'}")
    ok = bool(status.extra.get("groups_found"))  # set only when the login and the device list worked
    nodes = []
    if status.reachable:
        print(f"NODES: {status.nodes}")
        print(f"ONLINE: {status.online}")
        try:
            nodes = client.list_nodes()
        except Exception as exc:  # noqa: BLE001 - the status above already said why; only for the counts below
            print(f"LIST_ERROR: {type(exc).__name__}")
    # How many approved Orbit devices have a MeshCentral link, and how many of those MeshCentral lists.
    try:
        from ..db import make_engine, make_sessionmaker
        from ..models import Device

        engine = make_engine(settings.database_url)
        try:
            with make_sessionmaker(engine)() as db:
                linked = set(
                    db.scalars(
                        select(Device.mesh_node_id).where(Device.state == "approved", Device.mesh_node_id.is_not(None))
                    )
                )
                total = db.scalar(select(func.count()).select_from(Device).where(Device.state == "approved")) or 0
        finally:
            engine.dispose()
        seen = {n.node_id for n in nodes}
        print(f"DEVICES_APPROVED: {total}")
        print(f"DEVICES_LINKED: {len(linked)}")
        print(f"DEVICES_LINKED_SEEN: {len(linked & seen)}")
        print(f"DEVICES_LINKED_ONLINE: {sum(1 for n in nodes if n.online and n.node_id in linked)}")
    except Exception as exc:  # noqa: BLE001 - the database is optional for this check
        print(f"DB: not read ({type(exc).__name__})")
    print("RESULT: OK" if ok else "RESULT: PROBLEM")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
