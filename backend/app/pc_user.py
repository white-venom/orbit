"""The person shown next to a PC's name in every table (request 103).

Rule: the person name set in the PC's details (`Device.assigned_user`, "Edit details" / Orbit Setup); when that is
empty, the Windows user signed in now (the live `logged_in_user`, domain part cut: "OFFICE\\sujeet" -> "sujeet");
when neither is known, nothing (None, never a placeholder).
"""

from __future__ import annotations

# Service accounts that are never a person (a session helper or the console shows them on some PCs).
_NOT_A_PERSON = frozenset({"system", "local service", "network service", "anonymous logon"})


def bare_user(name: str | None) -> str | None:
    """"OFFICE\\sujeet" / "sujeet@office" -> "sujeet"; empty or a service account -> None."""
    if not name:
        return None
    n = name.strip().split("\\")[-1].split("@")[0].strip()
    if not n or n.lower() in _NOT_A_PERSON or n.lower().startswith(("dwm-", "umfd-")) or n.endswith("$"):
        return None
    return n


def pc_user_name(assigned_user: str | None, logged_in_user: str | None = None) -> str | None:
    """The user name to show for a PC: the details' person name, else the signed-in Windows user, else None."""
    person = (assigned_user or "").strip()
    return person or bare_user(logged_in_user)
