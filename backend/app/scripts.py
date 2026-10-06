"""Script library and script runs (req 28): super admins keep the scripts; staff with scripts.run run them on
devices through MeshCentral as SYSTEM (or as the logged-in user).

- Every change to a script bumps its version and recomputes the SHA-256 of its body. The run dialog, the job and
  the audit log show both, so everyone can tell exactly which code ran.
- A run is a control job of kind "script.run" whose params are a snapshot of the script (body, shell, run as,
  timeout, version, sha256). A later edit never changes a job that is already queued; the handler refuses a body
  whose hash no longer matches the snapshot.
- A script that jobs used is never deleted, only turned off (the job history keeps pointing at it).
- The shell decides where a script can run (app/linux.py): bash only on Linux devices, PowerShell and cmd only on
  Windows ones. A run (and its retry) naming a device of the other kind is refused with the names (409 wrong_os).
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .jobs import Handler, JobContext, TargetOutcome, register
from .linux import shell_fits
from .mesh import CommandResult
from .models import ControlJob, Device, Script, User

KIND = "script.run"
MIN_TIMEOUT = 10
MAX_TIMEOUT = 3600
MAX_BODY = 100_000  # characters
ScriptShell = Literal["powershell", "cmd", "bash"]  # bash: Linux devices only
RunAs = Literal["system", "user"]
SHELL_LABEL = {"powershell": "PowerShell", "cmd": "cmd", "bash": "bash"}


def check_os(shell: str, devices: list[Device]) -> None:
    """409 wrong_os when a device can't run this shell: bash needs Linux, PowerShell and cmd need Windows."""
    wrong = sorted(d.hostname for d in devices if not shell_fits(shell, d))
    if not wrong:
        return
    names = ", ".join(wrong[:10]) + (f" and {len(wrong) - 10} more" if len(wrong) > 10 else "")
    if shell == "bash":
        why = f"This is a bash script: it runs only on Linux devices. Not Linux: {names}"
    else:
        what = SHELL_LABEL.get(shell, shell)
        why = f"This is a {what} script: it runs only on Windows devices. Linux devices: {names} (use a bash script)"
    raise ApiError(409, "wrong_os", why)


def body_sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def run_as_label(run_as: str) -> str:
    return "the logged-in user" if run_as == "user" else "SYSTEM"


def job_params(s: Script) -> dict[str, Any]:
    """The snapshot a job runs: nothing in it changes when the script is edited later."""
    return {
        "script_id": s.id,
        "name": s.name,
        "version": s.version,
        "sha256": s.sha256,
        "shell": s.shell,
        "run_as": s.run_as,
        "timeout_seconds": s.timeout_seconds,
        "body": s.body,
    }


def job_title(s: Script) -> str:
    return f"Script: {s.name} (v{s.version})"


def audit_detail(params: dict[str, Any]) -> dict[str, Any]:
    """What the audit log keeps about a run: which script, which version and its hash (not the body)."""
    return {
        "script": {
            "id": params.get("script_id"),
            "name": params.get("name"),
            "version": params.get("version"),
            "sha256": params.get("sha256"),
        },
        "run_as": params.get("run_as"),
    }


def used_by_jobs(db: Session, script_id: int) -> bool:
    return (
        db.scalar(
            select(ControlJob.id)
            .where(ControlJob.kind == KIND, ControlJob.params["script_id"].as_integer() == script_id)
            .limit(1)
        )
        is not None
    )


def outcome_of(result: CommandResult) -> TargetOutcome:
    """ok when MeshCentral says so and the exit code is 0 (or none was reported); otherwise failed."""
    code = result.exit_code
    output = result.output or None
    if result.ok and code in (None, 0):
        return TargetOutcome("ok", None, output, code)
    reason = result.error or (f"Exit code {code}" if code is not None else "The script failed")
    return TargetOutcome("failed", reason, output, code)


def _run(ctx: JobContext) -> TargetOutcome:
    p = ctx.params
    body = str(p.get("body") or "")
    if not body.strip():
        return TargetOutcome("failed", "The script is empty")
    if body_sha256(body) != p.get("sha256"):
        return TargetOutcome("failed", "The script does not match its checksum; it was not run")
    shell: ScriptShell = p.get("shell") if p.get("shell") in ("cmd", "bash") else "powershell"  # type: ignore[assignment]
    if (shell == "bash") != (ctx.os_family == "linux"):
        # The run endpoint refuses this already; a device whose OS changed since (reinstalled) ends here.
        return TargetOutcome("failed", f"A {SHELL_LABEL[shell]} script can't run on this device's operating system")
    timeout = min(MAX_TIMEOUT, max(MIN_TIMEOUT, int(p.get("timeout_seconds") or 300)))
    result = ctx.mesh.run_command(
        ctx.node_id, body, shell=shell, as_user=p.get("run_as") == "user", timeout_seconds=timeout
    )
    return outcome_of(result)


def _retry_check(db: Session, job: ControlJob, devices: list[Device], user: User, **_: object) -> dict[int, str]:
    """A retry runs the same snapshot again, so only while the script is still on and unchanged."""
    p = job.params or {}
    s = db.get(Script, int(p.get("script_id") or 0))
    if s is None or not s.is_active:
        raise ApiError(409, "script_inactive", "This script was deleted or turned off, so it can't run again")
    if s.sha256 != p.get("sha256"):
        raise ApiError(
            409,
            "script_changed",
            f"The script changed since this job (version {p.get('version')}, now {s.version}). "
            "Run it again from the Scripts page.",
        )
    check_os(str(p.get("shell") or "powershell"), devices)
    return {}


# The runner's own limit for a target left "running" (e.g. after a restart of Orbit): the longest script plus a
# margin for MeshCentral to hand back the output.
register(KIND, Handler(run=_run, timeout_seconds=MAX_TIMEOUT + 300, extra={"retry": _retry_check}))
