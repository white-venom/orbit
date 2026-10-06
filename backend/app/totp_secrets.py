"""2-step (TOTP) secrets kept encrypted in the database (users.totp_secret, users.totp_pending_secret).

A database backup then does not expose anyone's second factor. The key is the app's secret box (Fernet,
ORBIT_ENCRYPTION_KEY). A value without the Fernet prefix is a legacy plain secret: it is accepted once and
encrypted again at the next good code; the start-up step encrypts what is left. A value that is encrypted but
can't be decrypted (the key changed) fails closed: the sign-in is refused with a clear message, never a crash.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import User
from .security import SecretBox

log = logging.getLogger("orbit.totp_secrets")

# Every Fernet token starts with "gAAAA" (version byte + timestamp). A TOTP secret is base32 (upper case A-Z, 2-7),
# so a plain one can never start with it.
FERNET_PREFIX = "gAAAA"
UNREADABLE_MESSAGE = "2-step codes can't be read: reset 2-step for this user"


class TotpSecretUnreadableError(Exception):
    """The stored secret is encrypted with another key (or damaged)."""


def is_encrypted(stored: str) -> bool:
    return stored.startswith(FERNET_PREFIX)


def seal(box: SecretBox, plain: str) -> str:
    return box.encrypt(plain)


def unseal(box: SecretBox, stored: str) -> str:
    """The plain secret of a stored value (encrypted or legacy plain). Raises TotpSecretUnreadableError."""
    if not is_encrypted(stored):
        return stored
    plain = box.decrypt(stored)
    if plain is None:
        raise TotpSecretUnreadableError
    return plain


def encrypt_plain_secrets(db: Session, box: SecretBox) -> int:
    """Start-up step: encrypt every legacy plain secret. Idempotent. Returns how many values it encrypted."""
    count = 0
    for user in db.scalars(select(User).where(User.totp_secret.is_not(None) | User.totp_pending_secret.is_not(None))):
        if user.totp_secret and not is_encrypted(user.totp_secret):
            user.totp_secret = seal(box, user.totp_secret)
            count += 1
        if user.totp_pending_secret and not is_encrypted(user.totp_pending_secret):
            user.totp_pending_secret = seal(box, user.totp_pending_secret)
            count += 1
    if count:
        db.commit()
        log.info("2-step secrets: encrypted %d plain value(s)", count)
    return count
