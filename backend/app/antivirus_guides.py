"""Antivirus guides (request 139): a small catalogue of known products, each with plain steps to add Orbit to its
trusted list, and the risk one PC's antivirus is to PC Helper (device detail field `av_risk`).

The steps are written from how each product is commonly laid out and are NOT checked on a real PC yet
(steps_checked = False): menu names can differ a little between versions.
"""

from __future__ import annotations

import re
from typing import Any

# What to trust. The processes only matter if the product asks for programs instead of folders.
FOLDERS = [
    r"C:\Program Files\Orbit",
    r"C:\ProgramData\Orbit",
    r"C:\Program Files\Zabbix Agent 2",
    r"C:\Program Files\Mesh Agent",
]
PROCESSES = ["OrbitMonitor.exe", "zabbix_agent2.exe", "MeshAgent.exe", "powershell.exe (only when Orbit tasks run)"]

# Everything a blocking antivirus may break, one line each.
MAY_AFFECT = [
    "PC Helper may not install",
    "Updates may fail or roll back",
    "Orbit Doctor's self-repair may be blocked",
    "Monitoring data may stop (Orbit Monitor blocked)",
    "Remote control and screenshots may stop (Mesh Agent blocked)",
    "The blocks (USB, downloads, copy-paste) may not be applied",
    "The antivirus may quarantine Orbit files later, even if the install worked",
]
SHORT_AFFECT = "install, updates, self-repair, monitoring, remote control, blocks"
AFTER_STEP = "After adding the trusted folders, open this PC's page in Orbit and click Update to latest or Repair PC Helper."
NAMES_NOTE = "Menu names can differ a little between versions."


def _guide(pid: str, name: str, patterns: list[str], steps: list[str]) -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "patterns": patterns,
        "steps": steps,
        "folders": FOLDERS,
        "processes": PROCESSES,
        "steps_checked": False,
        "checked_note": "Steps checked: not yet on a real PC. " + NAMES_NOTE,
        "tested_note": f"Orbit has not been tested with {name} yet: it may still interfere.",
        "after_step": AFTER_STEP,
        "needs_action": True,
    }


GUIDES: list[dict[str, Any]] = [
    _guide(
        "360",
        "360 Total Security",
        [r"(?<!norton )\b360\b", r"qihoo"],
        [
            "Open 360 Total Security and click the menu (three lines) at the top right, then Settings.",
            "Open Whitelist (it can also be called Trust list or Exclusions).",
            "Click Add folder and add each folder from the list below, one by one.",
            "In Settings, find Real-time protection and Active Defense (names vary). Add the same folders there if it asks.",
            "If it shows a Sandbox or Quarantine list, restore anything from Orbit and choose Trust.",
            "Close the window. Do not turn the antivirus off; the trusted list is enough.",
        ],
    ),
    _guide(
        "quickheal",
        "Quick Heal",
        [r"quick\s*heal", r"seqrite\s*quick"],
        [
            "Open Quick Heal and click Settings at the top.",
            "Go to Internet and Network, or Files and Folders (the name depends on the version), then Exclusions.",
            "Click Add under Files and Folders exclusions.",
            "Add each folder from the list below and choose to exclude it from Real-time scan and Behaviour detection.",
            "Also open Behaviour Detection or Ransomware protection and add the same folders to its exclusions if it has the option.",
            "Click Save.",
        ],
    ),
    _guide(
        "seqrite",
        "Seqrite",
        [r"seqrite"],
        [
            "Open Seqrite on the PC. If the PC is managed by the Seqrite console, ask its admin to add the folders there instead.",
            "Click Settings, then Exclusions (it can be under File and folders).",
            "Click Add and add each folder from the list below.",
            "Choose all the scan types (real-time, behaviour, ransomware) if it asks.",
            "Click Save.",
        ],
    ),
    _guide(
        "k7",
        "K7 Total Security",
        [r"\bk7\b"],
        [
            "Open K7 Total Security and click Settings.",
            "Open Virus Protection (or Antivirus), then Real-time Protection and Exclusions.",
            "Click Add and add each folder from the list below.",
            "Open Advanced Settings, then the Firewall or Behaviour section if you see one, and trust the same folders.",
            "Click Save or OK.",
        ],
    ),
    _guide(
        "kaspersky",
        "Kaspersky",
        [r"kaspersky"],
        [
            "Open Kaspersky and click the gear (Settings) at the bottom left.",
            "Click Security Settings or Threats and Exclusions, then Manage exclusions.",
            "Click Add and add each folder from the list below.",
            "Then open Specify trusted applications and add the Orbit programs from the list below if it asks for programs.",
            "Click Save.",
        ],
    ),
    _guide(
        "eset",
        "ESET",
        [r"\beset\b", r"nod32"],
        [
            "Open ESET and press F5 (or click Setup, then Advanced setup).",
            "Open Detection engine, then Exclusions (or Performance exclusions).",
            "Click Edit next to Performance exclusions, then Add.",
            "Add each folder from the list below.",
            "Click OK, then OK again.",
        ],
    ),
    _guide(
        "avast",
        "Avast",
        [r"avast"],
        [
            "Open Avast and click Menu, then Settings.",
            "Open General, then Exceptions.",
            "Click Add exception and add each folder from the list below.",
            "Also open Protection, then Core Shields, and look for an Exceptions or Exclusions option there (names vary).",
            "Close the window.",
        ],
    ),
    _guide(
        "avg",
        "AVG",
        [r"\bavg\b"],
        [
            "Open AVG and click Menu, then Settings.",
            "Open General, then Exceptions.",
            "Click Add exception and add each folder from the list below.",
            "If it also has Core Shields exceptions, add the same folders there.",
            "Close the window.",
        ],
    ),
    _guide(
        "norton",
        "Norton",
        [r"norton", r"symantec"],
        [
            "Open Norton, click Settings, then Antivirus.",
            "Open the Scans and Risks tab.",
            "Next to Exclusions / Low Risks, click Configure, then Add Folders.",
            "Add each folder from the list below. Do this for both Scan Exclusions and Auto-Protect Exclusions.",
            "Click Apply, then Close.",
        ],
    ),
    _guide(
        "mcafee",
        "McAfee",
        [r"mcafee"],
        [
            "Open McAfee and click My Protection, then Real-Time Scanning.",
            "Click Excluded Files (it can also be called Exclusions).",
            "Click Add file or Add folder and add each folder from the list below.",
            "Click Turn Off only if it asks you to confirm adding; do not turn protection off for good.",
            "Close the window.",
        ],
    ),
    _guide(
        "bitdefender",
        "Bitdefender",
        [r"bitdefender"],
        [
            "Open Bitdefender and click Protection on the left.",
            "Under Antivirus, click Settings, then Manage exceptions.",
            "Click Add an exception and add each folder from the list below.",
            "Choose to exclude it from the on-access scan and from Advanced Threat Defense if it asks.",
            "Click Save.",
        ],
    ),
    _guide(
        "trend",
        "Trend Micro",
        [r"trend\s*micro", r"titanium"],
        [
            "Open Trend Micro and click Settings (the gear).",
            "Open Exception List (it can be under Computer / Files or Scan settings).",
            "Click Add and add each folder from the list below.",
            "Click OK or Save.",
        ],
    ),
    _guide(
        "sophos",
        "Sophos",
        [r"sophos"],
        [
            "Open Sophos Endpoint on the PC. If the PC is managed from Sophos Central, ask its admin to add the exclusions there.",
            "In Sophos Central: Endpoint Protection, Policies, Threat Protection, then Exclusions.",
            "Add each folder from the list below as a Windows file or folder exclusion.",
            "Save the policy and wait a few minutes for the PC to get it.",
        ],
    ),
    {
        "id": "defender",
        "name": "Windows Defender",
        "patterns": [r"defender", r"windows security", r"microsoft security"],
        "steps": [
            "No action needed: Orbit works with Windows Defender.",
            "Orbit adds its own folders to Defender's allowed list when PC Helper is installed.",
        ],
        "folders": FOLDERS,
        "processes": PROCESSES,
        "steps_checked": False,
        "checked_note": "Steps checked: not yet on a real PC. " + NAMES_NOTE,
        "tested_note": "Orbit works with Windows Defender.",
        "after_step": "",
        "needs_action": False,
    },
    _guide(
        "other",
        "Other antivirus",
        [],
        [
            "Open the antivirus program on the PC.",
            "Find its Settings, then a page called Exclusions, Exceptions, Whitelist or Trusted list.",
            "Add each folder from the list below as a trusted folder.",
            "If it also has a Real-time, Behaviour or Ransomware protection page with its own list, add the folders there too.",
            "If it asks for programs instead of folders, add the programs from the list below.",
            "Save, and restore anything it already quarantined from Orbit folders.",
        ],
    ),
]


def public_guides() -> list[dict[str, Any]]:
    """What GET /api/antivirus/guides returns."""
    return [{k: v for k, v in g.items() if k != "patterns"} for g in GUIDES]


def match(name: str | None) -> dict[str, Any] | None:
    """The catalogue entry for a product name the PC reported (case-insensitive), or None when it is not known."""
    text = (name or "").strip()
    if not text:
        return None
    for g in GUIDES:
        if any(re.search(p, text, re.I) for p in g["patterns"]):
            return g
    return None


def list_brief(d: Any) -> tuple[str | None, str]:
    """(product name, "none" | "may_block") for the Devices list: no database query, so "blocked" (it needs the PC's
    last update result) is left to the device page. Windows Defender alone is "none"."""
    from .agent_auto import antivirus_name

    name = antivirus_name(d)
    if not name:
        return None, "none"
    g = match(name)
    return name, "none" if g is not None and g["id"] == "defender" else "may_block"


def assess(d: Any, update_status: str | None, update_error: str | None) -> dict[str, Any] | None:
    """The antivirus risk of one PC for the device page; None when the PC reports no antivirus at all.

    blocked = the last PC Helper update / repair failed with an antivirus-type reason; may_block = a non-Defender
    product is on; none = Windows Defender only.
    """
    from .agent_auto import antivirus_name, pc_side_reason

    name = antivirus_name(d)
    if not name:
        return None
    g = match(name)
    defender = g is not None and g["id"] == "defender"
    reason = pc_side_reason(update_error, d) if update_status in ("failed", "rejected") else None
    is_block = bool(reason and "blocked a file" in reason)
    if defender and not is_block:
        risk = "none"
    elif is_block:
        risk = "blocked"
    else:
        risk = "may_block"
    sec = d.security if isinstance(getattr(d, "security", None), dict) else {}
    av = sec.get("orbit_av") if isinstance(sec.get("orbit_av"), dict) else {}
    return {
        "name": name,
        "known_product_id": g["id"] if g and g["id"] != "other" else None,
        "third_party": not defender,
        "risk": risk,
        "seen_at": av.get("collected_at"),
        "last_error": (update_error or "")[:300] if is_block else None,
    }
