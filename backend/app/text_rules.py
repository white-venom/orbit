"""Text rules for restriction input, kept in one place (security review C21.8 and C21.15).

Free text (a reason, a note, the user name typed on a PC): invisible characters are removed. That means ASCII
controls, Unicode format characters (category Cf: zero-width and bidirectional marks), line and paragraph separators
and a few blank "letters" that draw nothing (Hangul fillers, Braille blank). They can change how a name reads on the
dashboard or in the Events list.

Wi-Fi names (SSIDs) that the agent will accept. The agent's check is `Test-PolSsid` in
agent/policy/OrbitPolicy.Common.ps1 and must stay equal to `ssid_problem()` here:
1 to 32 bytes in UTF-8, no double quote, no control character (U+0000-U+001F, U+007F), no Unicode format character
(category Cf), and no trailing backslash (netsh would read it as an escape). A name that breaks a rule is refused with
a clear message when it is saved, so the agent never has to refuse a whole setting.
"""

from __future__ import annotations

import re
import unicodedata

SSID_MAX_BYTES = 32
_BLANK_LETTERS = frozenset("ᅟᅠ⠀ㅤﾠ᠎")
_SSID_BAD = re.compile(r'["\x00-\x1f\x7f]')


def is_invisible(ch: str) -> bool:
    return ch in _BLANK_LETTERS or unicodedata.category(ch) in ("Cf", "Cc", "Zl", "Zp", "Cs", "Co", "Cn")


def strip_invisible(text: str) -> str:
    """The text without invisible characters (a Unicode space like NBSP is not removed; it counts as a space)."""
    return "".join(ch for ch in text if not is_invisible(ch) or ch in "\t\r\n")


def ssid_problem(name: str) -> str | None:
    """Why the agent would refuse this Wi-Fi name (plain English), or None when it is fine."""
    if not name:
        return "the name is empty"
    if len(name.encode("utf-8")) > SSID_MAX_BYTES:
        return f"it is longer than {SSID_MAX_BYTES} bytes"
    if _SSID_BAD.search(name):
        return "it has a quote or a control character"
    if any(unicodedata.category(ch) == "Cf" for ch in name):
        return "it has an invisible Unicode character (copy-paste can add one): type the name again"
    if name.endswith("\\"):
        return "it ends with a backslash, which Windows cannot take in a Wi-Fi name here"
    return None
