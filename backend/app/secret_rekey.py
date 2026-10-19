"""Start-up step: lock every stored secret with the current key (ORBIT_ENCRYPTION_KEY).

Secrets saved before the key was set were encrypted with a key derived from ORBIT_SECRET_KEY. The secret box still
reads them; this step encrypts them again with the new key, so a later change of ORBIT_SECRET_KEY (everyone signs in
again) loses nothing. Idempotent: a value the current key already reads is left alone. A value no key reads is left as
it is (its own feature reports it, e.g. "2-step codes can't be read").
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Firewall, InstallCode, User
from .security import SecretBox
from .totp_secrets import is_encrypted

log = logging.getLogger("orbit.secret_rekey")

# (model, column names) of every value kept with the secret box.
SECRET_COLUMNS: list[tuple[type, tuple[str, ...]]] = [
    (User, ("totp_secret", "totp_pending_secret")),
    (Firewall, ("snmp_secret", "api_token_secret")),
    (InstallCode, ("code_secret",)),
]


def rekey_secrets(db: Session, box: SecretBox) -> int:
    """Encrypt again with the current key every value only an older key reads. Returns how many it changed."""
    count = 0
    for model, columns in SECRET_COLUMNS:
        for row in db.scalars(select(model)):
            for col in columns:
                value = getattr(row, col)
                # Legacy plain 2-step secrets are not Fernet tokens; app/totp_secrets.py encrypts those.
                if value and is_encrypted(value) and box.needs_rekey(value):
                    setattr(row, col, box.rekey(value))
                    count += 1
    if count:
        db.commit()
        log.info("Stored secrets: %d value(s) locked with the current encryption key", count)
    return count
