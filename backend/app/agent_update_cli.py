"""Register signed agent packages. Run inside the backend container by infra/tools/Publish-OrbitAgentUpdate.ps1:

    python -m app.agent_update_cli register /srv/agent-packages/0.2.0
    python -m app.agent_update_cli register-rollback /srv/agent-packages/0.1.0
    python -m app.agent_update_cli register /srv/agent-packages/linux/0.1.1 --platform linux
    python -m app.agent_update_cli list

The folder must sit in ORBIT_AGENT_PACKAGES_DIR and be named after the version. The signature is checked
with <packages dir>/update-pubkey.txt (or --pubkey), the same public key the installer gives every PC.
Prints one JSON line; exit code 0 = OK, 2 = refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

from . import agent_updates as au
from .config import get_settings
from .db import make_engine, make_sessionmaker
from .models import AgentVersion
from .timeutil import iso


def _version_json(v: AgentVersion) -> dict[str, Any]:
    return {
        "version": v.version,
        "platform": v.platform or au.WINDOWS,
        "published_at": iso(v.published_at),
        "file_count": v.file_count,
        "package_sha256": v.package_sha256,
        "key_id": v.key_id,
        "rollback_expires_at": iso(v.rollback_expires_at) if v.rollback_expires_at else None,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.agent_update_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("register", "register-rollback"):
        s = sub.add_parser(name)
        s.add_argument("folder")
        s.add_argument("--pubkey", help="default: <packages dir>/update-pubkey.txt")
        s.add_argument("--by", default="operator", help="who published it (shown on the dashboard)")
        s.add_argument("--platform", choices=au.PLATFORMS, default=au.WINDOWS, help="linux: <packages>/linux/<v>")
    sub.add_parser("list")
    args = p.parse_args(argv)

    settings = get_settings()
    root = Path(settings.agent_packages_dir).resolve()
    factory = make_sessionmaker(make_engine(settings.database_url))
    try:
        with factory() as db:
            if args.cmd == "list":
                rows = db.scalars(select(AgentVersion)).all()
                print(json.dumps({"ok": True, "versions": [_version_json(v) for v in rows]}))
                return 0
            folder = Path(args.folder).resolve()
            parent = root / au.LINUX if args.platform == au.LINUX else root
            if folder.parent != parent:
                raise au.PackageError(f"Copy the package to {parent}/<version>/ first (got {folder})")
            pub_path = Path(args.pubkey) if args.pubkey else root / "update-pubkey.txt"
            if not pub_path.is_file():
                raise au.PackageError(f"Public key not found: {pub_path}")
            pub = au.load_public_key(pub_path.read_text(encoding="utf-8"))
            if args.cmd == "register":
                row, created = au.register_version(db, folder, pub, published_by=args.by, platform=args.platform)
                print(json.dumps({"ok": True, "created": created, **_version_json(row)}))
            else:
                row = au.register_rollback(db, folder, pub, platform=args.platform)
                print(json.dumps({"ok": True, **_version_json(row)}))
            return 0
    except au.PackageError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
