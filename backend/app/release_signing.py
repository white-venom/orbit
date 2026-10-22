"""Signing PC Helper releases from the dashboard (request 138; docs/setup/signing-from-the-dashboard.md).

The private update signing key never leaves the host PC, and the Orbit server never sees the signing passphrase in
clear text:
- The Orbit Signer (infra/host/signer/Orbit-Signer.ps1) runs on the host PC as the operator. It connects OUT to this
  API (no listening port on the host), sends a heartbeat every ~30 s and asks for a job every ~3 s.
- Pairing: a super admin makes a one-time code (10 minutes, single use, only its SHA-256 is kept). The signer's
  installer sends it with a new RSA-3072 public key and gets a token (only its SHA-256 is kept). One signer is active;
  pairing again replaces it.
- A job: the browser encrypts the passphrase with the signer's public key (RSA-OAEP SHA-256) and posts the
  ciphertext. The server stores it until the signer picks the job up, then deletes it at once. A job not picked up
  within 10 minutes expires (ciphertext deleted). One job at a time. A version already on the server is refused.
- The signer builds, signs and uploads the release; the upload runs exactly the checks of a manual "Upload release"
  (app/agent_releases.import_release).
- 5 wrong passphrases within an hour: new jobs are refused for an hour (audited).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import agent_installer as ai
from . import agent_releases as ar
from . import agent_updates as au
from .config import Settings
from .models import ReleaseSigner, ReleaseSignerCode, ReleaseSignJob
from .timeutil import as_utc, utcnow

CODE_TTL = timedelta(minutes=10)
JOB_PICKUP_TTL = timedelta(minutes=10)  # a waiting job expires (and its ciphertext is deleted) after this
JOB_STALE = timedelta(minutes=30)  # a running job with no report for this long has failed
ONLINE_WITHIN = timedelta(seconds=90)  # heartbeat every ~30 s
WRONG_PASSPHRASE_LIMIT = 5
WRONG_PASSPHRASE_WINDOW = timedelta(hours=1)
KEY_BITS = (3072, 4096)
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_GROUPS = 4
TOKEN_SCHEME = "orbit-signer"
WAITING, RUNNING, DONE, FAILED, EXPIRED, CANCELLED = "waiting", "running", "done", "failed", "expired", "cancelled"
ACTIVE_STATES = (WAITING, RUNNING)
STEP_STATES = ("waiting", "running", "done", "failed", "skipped")
WRONG_PASSPHRASE = "wrong_passphrase"
_V = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,6}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,128}$")

# The pipeline, in order. publish_setup off: the two Orbit Setup steps are "skipped".
STEPS = ("prepare", "build", "sign", "upload", "setup_server", "setup_site")
SETUP_STEPS = ("setup_server", "setup_site")


class SigningError(Exception):
    """A refused request: HTTP status, code and a plain-English message."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------------------------- hashes and keys


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_code(code: str) -> str:
    return re.sub(r"[\s-]", "", code or "").upper()


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(4 * CODE_GROUPS))
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _b64_int(value: str, field: str) -> int:
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SigningError(422, "bad_key", f"The public key's {field} is not base64.") from exc
    if not raw:
        raise SigningError(422, "bad_key", f"The public key's {field} is empty.")
    return int.from_bytes(raw, "big")


def key_id_of(n_b64: str) -> str:
    """Like the update key's key_id: the first 16 hex characters of the SHA-256 of the modulus bytes."""
    n = _b64_int(n_b64, "n")
    return hashlib.sha256(n.to_bytes((n.bit_length() + 7) // 8, "big")).hexdigest()[:16]


def check_public_key(n_b64: str, e_b64: str) -> tuple[str, int]:
    """(key_id, size in bits) of a valid RSA public key of 3072 or 4096 bits. Raises SigningError."""
    if len(n_b64) > 1024 or len(e_b64) > 16:
        raise SigningError(422, "bad_key", "The public key is too long.")
    n, e = _b64_int(n_b64, "n"), _b64_int(e_b64, "e")
    try:
        key = rsa.RSAPublicNumbers(e, n).public_key()
    except ValueError as exc:
        raise SigningError(422, "bad_key", "The public key is not a valid RSA key.") from exc
    if key.key_size not in KEY_BITS or e < 3 or e % 2 == 0:
        raise SigningError(422, "bad_key", "The signer's key must be an RSA key of 3072 bits.")
    return key_id_of(n_b64), key.key_size


def check_ciphertext(enc_b64: str, signer: ReleaseSigner) -> str:
    """The encrypted passphrase must be one RSA block for the signer's key (base64). Never decrypted here."""
    try:
        raw = base64.b64decode(enc_b64 or "", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SigningError(422, "validation_error", "The encrypted passphrase is not valid.") from exc
    n = _b64_int(signer.key_n, "n")
    if len(raw) != (n.bit_length() + 7) // 8:
        raise SigningError(422, "validation_error", "The encrypted passphrase is not for the signer's key.")
    return base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------------------------- signer


def active_signer(db: Session) -> ReleaseSigner | None:
    return db.scalar(select(ReleaseSigner).where(ReleaseSigner.active.is_(True)).order_by(ReleaseSigner.id.desc()))


def signer_for_token(db: Session, header: str) -> ReleaseSigner | None:
    """The active signer when `header` is "Orbit-Signer <its token>" (constant-time compare of the hashes)."""
    scheme, _, value = (header or "").partition(" ")
    value = value.strip()
    if scheme.strip().lower() != TOKEN_SCHEME or not _TOKEN.match(value):
        return None
    signer = active_signer(db)
    if signer is None:
        return None
    if not hmac.compare_digest(sha256_hex(value).encode(), signer.token_hash.encode()):
        return None
    return signer


def is_online(signer: ReleaseSigner | None, now: datetime | None = None) -> bool:
    if signer is None or signer.last_seen_at is None:
        return False
    return (now or utcnow()) - as_utc(signer.last_seen_at) <= ONLINE_WITHIN


def make_code(db: Session, username: str) -> tuple[str, datetime]:
    """A new one-time pairing code; any older unused code stops working."""
    now = utcnow()
    db.execute(update(ReleaseSignerCode).where(ReleaseSignerCode.used_at.is_(None)).values(expires_at=now))
    code = new_code()
    expires = now + CODE_TTL
    db.add(
        ReleaseSignerCode(
            code_hash=sha256_hex(normalize_code(code)), created_at=now, created_by=username[:64], expires_at=expires
        )
    )
    db.flush()
    return code, expires


def code_pending(db: Session) -> datetime | None:
    """When the newest unused pairing code ends (None: no code waiting)."""
    now = utcnow()
    row = db.scalar(
        select(ReleaseSignerCode)
        .where(ReleaseSignerCode.used_at.is_(None))
        .order_by(ReleaseSignerCode.id.desc())
        .limit(1)
    )
    if row is None or as_utc(row.expires_at) <= now:
        return None
    return as_utc(row.expires_at)


@dataclass
class Paired:
    signer: ReleaseSigner
    token: str
    replaced: list[int]
    code_by: str


def pair(db: Session, code: str, n_b64: str, e_b64: str, host: str, user: str, version: str) -> Paired:
    """Uses a pairing code once and makes the new active signer. Raises SigningError (bad/used/expired code: 403)."""
    key_id, _ = check_public_key(n_b64, e_b64)
    clean = normalize_code(code)
    now = utcnow()
    row = None
    if re.fullmatch(rf"[{CODE_ALPHABET}]{{{4 * CODE_GROUPS}}}", clean):
        row = db.scalar(select(ReleaseSignerCode).where(ReleaseSignerCode.code_hash == sha256_hex(clean)))
    if row is None or row.used_at is not None or as_utc(row.expires_at) <= now:
        raise SigningError(
            403,
            "bad_pair_code",
            "This pairing code is wrong, used or expired. Make a new one: Agent updates > Signing > Pair the signer.",
        )
    # Single use, also when two requests race: only one UPDATE finds used_at still empty.
    won = db.execute(
        update(ReleaseSignerCode)
        .where(ReleaseSignerCode.id == row.id, ReleaseSignerCode.used_at.is_(None))
        .values(used_at=now)
    ).rowcount
    if won != 1:
        raise SigningError(403, "bad_pair_code", "This pairing code was already used. Make a new one.")
    old = list(db.scalars(select(ReleaseSigner).where(ReleaseSigner.active.is_(True))))
    for s in old:
        s.active = False
        s.unpaired_at = now
    # Jobs for the old signer can't be done by the new one (the passphrase was encrypted for the old key).
    for job in db.scalars(select(ReleaseSignJob).where(ReleaseSignJob.state.in_(ACTIVE_STATES))):
        _end(job, FAILED, "replaced", "The signer was paired again, so this job was stopped.", now)
    token = secrets.token_urlsafe(48)
    signer = ReleaseSigner(
        active=True,
        token_hash=sha256_hex(token),
        key_id=key_id,
        key_n=n_b64,
        key_e=e_b64,
        host_name=_clean_line(host, 64),
        user_name=_clean_line(user, 64),
        paired_at=now,
        paired_by=row.created_by,
        signer_version=_clean_line(version, 32),
    )
    db.add(signer)
    db.flush()
    return Paired(signer=signer, token=token, replaced=[s.id for s in old], code_by=row.created_by)


def unpair(db: Session) -> ReleaseSigner | None:
    signer = active_signer(db)
    if signer is None:
        return None
    now = utcnow()
    signer.active = False
    signer.unpaired_at = now
    for job in db.scalars(select(ReleaseSignJob).where(ReleaseSignJob.state.in_(ACTIVE_STATES))):
        _end(job, FAILED, "unpaired", "The signer was unpaired, so this job was stopped.", now)
    return signer


def _clean_line(text: str | None, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text or "")).strip()[:limit]


def heartbeat(db: Session, signer: ReleaseSigner, body: dict[str, Any]) -> None:
    signer.last_seen_at = utcnow()
    signer.signer_version = _clean_line(body.get("signer_version"), 32)
    main = _clean_line(body.get("main_version"), 32)
    signer.main_version = main if _V.match(main) else None
    signer.suggested_notes = _clean_line(body.get("suggested_notes"), 500)
    hp = body.get("key_has_passphrase")
    signer.key_has_passphrase = hp if isinstance(hp, bool) else None
    problem = _clean_line(body.get("problem"), 500)
    signer.problem = problem or None
    host, user = _clean_line(body.get("host_name"), 64), _clean_line(body.get("user_name"), 64)
    if host:
        signer.host_name = host
    if user:
        signer.user_name = user


# ---------------------------------------------------------------------------------------------- versions


def already_released(db: Session, settings: Settings, version: str) -> bool:
    """True when the Windows agent version is already on the Orbit server in any form (published update package,
    uploaded release, or an installer zip): versions never change."""
    if au.find_version(db, version, au.WINDOWS) is not None:
        return True
    if ar.stored_release(settings, version) is not None or ar.uploaded_package(settings, version):
        return True
    try:
        return ai.by_version(ai.installer_dirs(settings), version) is not None
    except OSError:
        return False


# ---------------------------------------------------------------------------------------------- jobs


def initial_steps(publish_setup: bool) -> list[dict[str, Any]]:
    return [
        {"step": s, "state": "skipped" if (s in SETUP_STEPS and not publish_setup) else "waiting", "text": ""}
        for s in STEPS
    ]


def _end(job: ReleaseSignJob, state: str, code: str | None, text: str | None, now: datetime) -> None:
    job.state = state
    job.enc_passphrase = None
    job.error_code = code
    job.error = text[:1000] if text else None
    job.finished_at = now
    job.updated_at = now
    if state != DONE:
        steps = [dict(s) for s in (job.steps or [])]
        for s in steps:
            if s.get("state") == "running":
                s["state"] = "failed"
        job.steps = steps


def tidy(db: Session, now: datetime | None = None) -> list[ReleaseSignJob]:
    """Ends waiting jobs nobody picked up within 10 minutes and running jobs that stopped reporting. Returns them."""
    now = now or utcnow()
    ended: list[ReleaseSignJob] = []
    for job in db.scalars(select(ReleaseSignJob).where(ReleaseSignJob.state.in_(ACTIVE_STATES))):
        if job.state == WAITING and now - as_utc(job.created_at) >= JOB_PICKUP_TTL:
            _end(
                job,
                EXPIRED,
                "not_picked_up",
                "The signer did not pick this job up within 10 minutes. Check that the operator is signed in on the "
                "Orbit PC, then try again.",
                now,
            )
            ended.append(job)
        elif job.state == RUNNING and now - as_utc(job.updated_at) >= JOB_STALE:
            _end(job, FAILED, "signer_silent", "The signer stopped reporting for 30 minutes.", now)
            ended.append(job)
    return ended


def active_job(db: Session) -> ReleaseSignJob | None:
    return db.scalar(
        select(ReleaseSignJob).where(ReleaseSignJob.state.in_(ACTIVE_STATES)).order_by(ReleaseSignJob.id.desc())
    )


def latest_job(db: Session) -> ReleaseSignJob | None:
    return db.scalar(select(ReleaseSignJob).order_by(ReleaseSignJob.id.desc()).limit(1))


def locked_until(db: Session, now: datetime | None = None) -> datetime | None:
    """After 5 wrong passphrases within an hour, new jobs wait until an hour after the newest of them."""
    now = now or utcnow()
    since = now - WRONG_PASSPHRASE_WINDOW
    times = sorted(
        as_utc(t)
        for t in db.scalars(
            select(ReleaseSignJob.finished_at).where(
                ReleaseSignJob.error_code == WRONG_PASSPHRASE, ReleaseSignJob.finished_at >= since
            )
        )
        if t is not None
    )
    if len(times) < WRONG_PASSPHRASE_LIMIT:
        return None
    until = times[-1] + WRONG_PASSPHRASE_WINDOW
    return until if until > now else None


def create_job(
    db: Session,
    settings: Settings,
    *,
    version: str,
    notes: str,
    use_for_new_installs: bool,
    publish_setup: bool,
    enc_passphrase: str,
    key_id: str,
    user_id: int,
    username: str,
) -> ReleaseSignJob:
    tidy(db)
    signer = active_signer(db)
    if signer is None:
        raise SigningError(409, "not_paired", "No signer is paired. Pair the signer on the Orbit PC first.")
    if key_id != signer.key_id:
        raise SigningError(
            409, "signer_changed", "The signer was paired again since this page loaded. Reload and try again."
        )
    if not is_online(signer):
        raise SigningError(
            409,
            "signer_offline",
            "The signer on the Orbit PC is not running. Sign in to the Orbit PC as the operator, then try again.",
        )
    until = locked_until(db)
    if until is not None:
        raise SigningError(
            429,
            "too_many_wrong_passphrases",
            "Signing is locked for an hour after 5 wrong passphrases. Try again later.",
        )
    if active_job(db) is not None:
        raise SigningError(409, "job_running", "A signing job is already running. Wait until it ends.")
    if not _V.match(version):
        raise SigningError(422, "validation_error", "The version must look like 1.2.3.")
    if signer.main_version and version != signer.main_version:
        raise SigningError(
            409,
            "version_changed",
            f"Main now holds PC Helper {signer.main_version}, not {version}. Reload and try again.",
        )
    if already_released(db, settings, version):
        raise SigningError(
            409,
            "already_released",
            f"PC Helper {version} is already on the Orbit server. Versions never change: raise agent\\VERSION on "
            "main first.",
        )
    clean_notes = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", notes or "").strip()
    if len(clean_notes) > 2000:
        raise SigningError(422, "validation_error", "Notes: at most 2000 characters.")
    enc = check_ciphertext(enc_passphrase, signer)
    now = utcnow()
    job = ReleaseSignJob(
        signer_id=signer.id,
        version=version,
        notes=clean_notes,
        use_for_new_installs=use_for_new_installs,
        publish_setup=publish_setup,
        enc_passphrase=enc,
        state=WAITING,
        steps=initial_steps(publish_setup),
        created_at=now,
        updated_at=now,
        created_by=username[:64],
        created_by_id=user_id,
    )
    db.add(job)
    db.flush()
    return job


def pick_up(db: Session, signer: ReleaseSigner) -> tuple[ReleaseSignJob, str] | None:
    """The waiting job for this signer, now running, with its ciphertext (deleted from the database here)."""
    tidy(db)
    job = db.scalar(
        select(ReleaseSignJob)
        .where(ReleaseSignJob.state == WAITING, ReleaseSignJob.signer_id == signer.id)
        .order_by(ReleaseSignJob.id)
        .limit(1)
    )
    if job is None or not job.enc_passphrase:
        return None
    enc = job.enc_passphrase
    now = utcnow()
    won = db.execute(
        update(ReleaseSignJob)
        .where(ReleaseSignJob.id == job.id, ReleaseSignJob.state == WAITING)
        .values(state=RUNNING, enc_passphrase=None, picked_at=now, updated_at=now)
    ).rowcount
    if won != 1:
        return None
    db.refresh(job)
    return job, enc


def signer_job(db: Session, signer: ReleaseSigner, job_id: int) -> ReleaseSignJob:
    job = db.get(ReleaseSignJob, job_id)
    if job is None or job.signer_id != signer.id:
        raise SigningError(404, "not_found", "No such job")
    return job


def report(db: Session, job: ReleaseSignJob, step: str, state: str, text: str) -> None:
    if job.state != RUNNING:
        raise SigningError(409, "job_ended", "This job has already ended.")
    if step not in STEPS or state not in STEP_STATES:
        raise SigningError(422, "validation_error", "Unknown step or state.")
    steps = [dict(s) for s in (job.steps or initial_steps(job.publish_setup))]
    for s in steps:
        if s["step"] == step:
            s["state"] = state
            s["text"] = _clean_line(text, 300)
    job.steps = steps
    job.updated_at = utcnow()


def finish(db: Session, job: ReleaseSignJob, ok: bool, code: str | None, text: str | None) -> bool:
    """Ends a running job. Returns True when this wrong passphrase starts the 1-hour lock."""
    if job.state != RUNNING:
        raise SigningError(409, "job_ended", "This job has already ended.")
    now = utcnow()
    if ok:
        if job.result is None:
            raise SigningError(409, "not_uploaded", "The release was not uploaded, so the job can't be done.")
        _end(job, DONE, None, None, now)
        return False
    clean_code = re.sub(r"[^a-z_]", "", (code or "failed").lower())[:32] or "failed"
    message = _clean_line(text, 1000) or "The signer stopped with an error."
    if clean_code == WRONG_PASSPHRASE:
        message = "Wrong passphrase"
    if clean_code == "cancelled":
        _end(job, CANCELLED, "cancelled", "Cancelled on the dashboard.", now)
        return False
    was_locked = locked_until(db, now) is not None
    _end(job, FAILED, clean_code, message, now)
    db.flush()
    return clean_code == WRONG_PASSPHRASE and not was_locked and locked_until(db, now) is not None


def cancel(db: Session, job: ReleaseSignJob) -> None:
    """A waiting job ends at once; a running one stops after its current step (the signer asks between steps)."""
    now = utcnow()
    if job.state == WAITING:
        _end(job, CANCELLED, "cancelled", "Cancelled on the dashboard.", now)
    elif job.state == RUNNING:
        job.cancel_requested = True
        job.updated_at = now
    else:
        raise SigningError(409, "job_ended", "This job has already ended.")
