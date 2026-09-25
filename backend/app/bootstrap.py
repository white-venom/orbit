"""Start-up tasks: first super admin and demo seed."""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import DEV_SECRET, Settings
from .models import User
from .security import hash_password

log = logging.getLogger("orbit")

DEV_ADMIN_USER = "admin"
DEV_ADMIN_PASSWORD = "orbit-admin-123"


def ensure_admin(db: Session, settings: Settings) -> User | None:
    if (db.scalar(select(func.count()).select_from(User)) or 0) > 0:
        return None
    username = settings.bootstrap_admin_user
    password = settings.bootstrap_admin_password
    if not username or not password:
        if settings.env == "prod" and settings.data_source != "demo":
            log.error(
                "No users exist and ORBIT_BOOTSTRAP_ADMIN_USER / ORBIT_BOOTSTRAP_ADMIN_PASSWORD are not set. "
                "Set them and restart to create the first super admin."
            )
            return None
        username, password = DEV_ADMIN_USER, DEV_ADMIN_PASSWORD
        banner = "!" * 72
        log.warning(
            "\n%s\n  DEFAULT SUPER ADMIN CREATED: %s / %s\n"
            "  CHANGE THIS PASSWORD NOW (or set ORBIT_BOOTSTRAP_ADMIN_*).\n%s",
            banner,
            username,
            password,
            banner,
        )
    if len(password) < 10:
        log.error("ORBIT_BOOTSTRAP_ADMIN_PASSWORD must be at least 10 characters; admin not created.")
        return None
    user = User(
        username=username,
        full_name="Super Admin",
        designation="Super Admin",
        role="super_admin",
        password_hash=hash_password(password),
        permissions=[],
        scope={"all": True, "branch_ids": [], "room_ids": []},
        # With real data the start-up password (the well-known dev default, or the one in the .env file)
        # must be replaced at first login. Demo mode keeps it so previews stay one-click.
        must_change_password=settings.data_source != "demo",
    )
    db.add(user)
    db.commit()
    return user


MIN_SECRET_LENGTH = 32


class InsecureConfigError(RuntimeError):
    pass


def warn_insecure(settings: Settings) -> None:
    """Log weak settings; in prod refuse to start with a known or short session secret
    (anyone who knows it can forge a super admin session cookie)."""
    if settings.env == "prod" and (settings.secret_key == DEV_SECRET or len(settings.secret_key) < MIN_SECRET_LENGTH):
        raise InsecureConfigError(
            f"ORBIT_SECRET_KEY must be a random value of at least {MIN_SECRET_LENGTH} characters in prod "
            "(bootstrap.sh generates one)."
        )
    if settings.secret_key == DEV_SECRET:
        log.warning("ORBIT_SECRET_KEY is the dev default. Set a long random value before going live.")
    if settings.env == "prod" and not settings.cookie_secure:
        log.warning("ORBIT_COOKIE_SECURE is off in prod. Turn it on when Orbit is served over HTTPS.")
    if not settings.encryption_key:
        log.warning("ORBIT_ENCRYPTION_KEY is not set; firewall secrets use a key derived from ORBIT_SECRET_KEY.")
