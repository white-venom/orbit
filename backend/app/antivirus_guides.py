"""Antivirus guides (request 139): a small catalogue of known products, each with plain steps to add Orbit to its
trusted list, and the risk one PC's antivirus is to PC Helper (device detail field `av_risk`).

Products marked steps_checked were installed in a Windows 11 lab VM and their steps follow what the product really
showed (with screenshots, and a short screen recording for the top two). The others are written from how each
product is commonly laid out (steps_checked = False): menu names can differ a little between versions.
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


# Screenshots and screen recordings are static files of the dashboard: frontend/public/av-guides/<product id>/.
SHOTS_BASE = "/av-guides"

# A text step, or (text, [(screenshot number, caption), ...]) for a step shown with screenshots step-N.png.
Step = str | tuple[str, list[tuple[int, str]]]


def _guide(
    pid: str,
    name: str,
    patterns: list[str],
    steps: list[Step],
    *,
    help_url: str | None = None,
    checked: tuple[str, str] | None = None,
    video: bool = False,
    menu_path: str | None = None,
    checked_note: str | None = None,
    tested_note: str | None = None,
) -> dict[str, Any]:
    """checked = (date YYYY-MM-DD, product version) when the steps were followed in a real install (lab VM).
    checked_note / tested_note replace the default notes (e.g. a product that was only partly checked)."""
    texts = [s if isinstance(s, str) else s[0] for s in steps]
    images = [
        [] if isinstance(s, str) else [{"src": f"{SHOTS_BASE}/{pid}/step-{n}.png", "caption": c} for n, c in s[1]]
        for s in steps
    ]
    if checked_note is None:
        if checked:
            checked_note = f"Steps checked on {checked[0]} with {checked[1]} on Windows 11. " + NAMES_NOTE
        else:
            checked_note = "Steps checked: not yet on a real PC. " + NAMES_NOTE
    if tested_note is None:
        tested_note = f"Orbit has not been tested with {name} yet: it may still interfere."
    return {
        "id": pid,
        "name": name,
        "patterns": patterns,
        "steps": texts,
        "step_images": images,
        "video": f"{SHOTS_BASE}/{pid}/how-to.webm" if video else None,
        "vendor_help_url": help_url,
        "menu_path": menu_path,
        "folders": FOLDERS,
        "processes": PROCESSES,
        "steps_checked": checked is not None,
        "checked_on": checked[0] if checked else None,
        "checked_version": checked[1] if checked else None,
        "checked_note": checked_note,
        "tested_note": tested_note,
        "after_step": AFTER_STEP,
        "needs_action": True,
    }


GUIDES: list[dict[str, Any]] = [
    _guide(
        "360",
        "360 Total Security",
        [r"(?<!norton )\b360\b", r"qihoo"],
        [
            (
                "Open 360 Total Security and click the menu (three lines) at the top right, then Settings.",
                [(1, "The menu at the top right, with Settings")],
            ),
            (
                "Click Trust List on the left, then Add Directory.",
                [(2, "Settings, Trust List: Add File and Add Directory")],
            ),
            (
                r"In Browse for Folder, open This PC, Windows (C:), Program Files, click Orbit, then OK.",
                [(3, r"Browse for Folder with C:\Program Files\Orbit selected")],
            ),
            (
                "It now shows as a Trusted directory. Click Add Directory again for each of the other folders below.",
                [(4, r"C:\Program Files\Orbit is a Trusted directory")],
            ),
            (
                "When all four folders show as Trusted directory, close Settings. Do not turn the antivirus off; "
                "the Trust List is enough.",
                [(5, "All four Orbit folders in the Trust List")],
            ),
            "If 360 already removed Orbit files, open Settings, Quarantine, select them and restore them.",
        ],
        help_url="https://www.360totalsecurity.com/en/help/360-total-security/",
        checked=("2026-10-24", "360 Total Security 12.0.0.1216"),
        menu_path="Menu (three lines) > Settings > Trust List > Add Directory",
        video=True,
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
        help_url="https://docs.quickheal.com/?p=1208",
        checked_note=(
            "Not checked in the lab yet: the Quick Heal trial asks for an email address and a phone number, "
            "each confirmed with a code, before it opens. "
            + NAMES_NOTE
        ),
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
            ("Open K7 Total Security and click Settings at the top.", [(1, "The K7 Settings page")]),
            (
                "Under Antivirus and Antispyware, click RealTime Protection, then 'Click here to Manage Exclusions'.",
                [(2, "Configure AntiVirus, Sentry tab, with the Manage Exclusions link")],
            ),
            (
                "Click Add Entry. Tick Exclude from RealTime Scanner, Exclude from Offline Scanner and Include "
                r"Subfolders, click Add Folder, pick C:\Program Files\Orbit and click OK.",
                [
                    (3, r"Browse for Folder with C:\Program Files\Orbit selected"),
                    (4, "The folder and the three ticks, before OK"),
                ],
            ),
            (
                "The folder is now in the Exclude List. Click Add Entry again for each of the other folders below.",
                [(5, r"C:\Program Files\Orbit in the Exclude List")],
            ),
            (
                "When all four folders are in the Exclude List, click OK, then Close.",
                [(6, "All four Orbit folders in the Exclude List")],
            ),
        ],
        help_url="https://support.k7computing.com/index.php?%2Fselfhelp%2Fview-article%2FHow-can-I-manage-exclusion=",
        checked=("2026-10-24", "K7 Total Security 16.00 (trial)"),
        menu_path="Settings > Antivirus and Antispyware > RealTime Protection > Manage Exclusions > Add Entry",
        video=True,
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
        help_url="https://support.kaspersky.com/kaspersky-for-windows/21.9/227390",
        checked_note=(
            "Not checked in the lab yet: Kaspersky Free is no longer offered and the trial needs a "
            "My Kaspersky account. "
            + NAMES_NOTE
        ),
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
        help_url="https://support.eset.com/en/kb2769",
        checked_note=(
            "Not checked in the lab yet: ESET installs without an account, but its window shows only the "
            "activation screen (an ESET HOME account, or an email address for the trial) until it is activated. "
            + NAMES_NOTE
        ),
    ),
    _guide(
        "avast",
        "Avast",
        [r"avast"],
        [
            ("Open Avast and click Menu at the top right, then Settings.", [(1, "The Avast menu with Settings")]),
            (
                "Settings opens on General. Click Exceptions, then Add exception.",
                [(2, "General, Exceptions: Add exception")],
            ),
            (
                "Avast asks three questions about the risk. Click Next, Next, then I understand risks.",
                [(3, "The questions before adding an exception")],
            ),
            (
                r"Open the File / Folder tab, type C:\Program Files\Orbit and click Add.",
                [(4, "Add exception, File / Folder tab, with the folder typed in")],
            ),
            (
                "The folder now shows in the list. Click Add exception again for each of the other folders below "
                "(the questions are asked only once).",
                [(5, r"C:\Program Files\Orbit\* in the Exceptions list")],
            ),
            ("When all four folders are in the list, click Close.", [(6, "All four Orbit folders in Exceptions")]),
        ],
        help_url="https://support.avast.com/en-us/article/antivirus-scan-exclusions/",
        checked=("2026-10-24", "Avast Free Antivirus 26.10"),
        menu_path="Menu > Settings > General > Exceptions > Add exception > File / Folder",
        tested_note=(
            "Orbit has not been tested with Avast yet. In the lab, AVG (the same engine) blocked PowerShell commands "
            "sent to the PC even with the folders trusted, so Orbit jobs that run PowerShell may be blocked."
        ),
    ),
    _guide(
        "avg",
        "AVG",
        [r"\bavg\b"],
        [
            ("Open AVG and click Menu at the top right, then Settings.", [(1, "The AVG menu with Settings")]),
            (
                "Settings opens on General. Click Exceptions.",
                [(2, "AVG Settings, General, with Exceptions on the list")],
            ),
            (
                r"Click Add exception, open the File / Folder tab, type C:\Program Files\Orbit and click Add. "
                "Do the same for each of the other folders below.",
                [],
            ),
            "When all four folders are in the list, click Close.",
            (
                "If AVG already shows 'Threat blocked' for an Orbit file, click More options, then Create exception "
                "(do not click Move to quarantine).",
                [(3, "AVG's Threat blocked pop-up: More options, Create exception")],
            ),
        ],
        help_url="https://support.avg.com/SupportArticleView?l=en&urlname=AVG-Antivirus-scan-exclusions",
        menu_path="Menu > Settings > General > Exceptions > Add exception > File / Folder",
        checked_note=(
            "Partly checked on 2026-10-24 with AVG AntiVirus Free 26.10 on Windows 11: the menu, Settings and the "
            "Threat blocked pop-up are real screenshots. The Exceptions page stopped responding in the lab, so the "
            "Add exception steps follow Avast, which has the same settings. " + NAMES_NOTE
        ),
        tested_note=(
            "In the lab AVG also blocked PowerShell commands sent to the PC (it named them IDP.HELU.PSE95, "
            "command line detection), even with the folders trusted: Orbit jobs that run PowerShell may be blocked."
        ),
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
        help_url="https://support.norton.com/sp/en/us/norton-360/home/solutions/v3672136",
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
        help_url="https://download.mcafee.com/products/webhelp/4/1033/guid-ba648b78-244a-47f1-8ad6-4a57ba8955bc.html",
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
        help_url="https://www.bitdefender.com/consumer/support/answer/13427/",
        checked_note=(
            "Not checked in the lab yet: Bitdefender Antivirus Free needs a Bitdefender Central account. "
            + NAMES_NOTE
        ),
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
        help_url="https://helpcenter.trendlife.com/en-us/article/tmka-14498/",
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
        help_url="https://docs.sophos.com/central/customer/help/en-us/ManageYourProducts/GlobalSettings/GlobalExclusions/index.html",
    ),
    {
        "id": "defender",
        "name": "Windows Defender",
        "patterns": [r"defender", r"windows security", r"microsoft security"],
        "steps": [
            "No action needed: Orbit works with Windows Defender.",
            "Orbit adds its own folders to Defender's allowed list when PC Helper is installed.",
        ],
        "step_images": [[], []],
        "video": None,
        "menu_path": "Windows Security > Virus & threat protection > Manage settings > Exclusions",
        "vendor_help_url": "https://support.microsoft.com/en-us/windows/add-an-exclusion-to-windows-security-811816c0-4dfd-af4a-47e4-c301afe13b26",
        "folders": FOLDERS,
        "processes": PROCESSES,
        "steps_checked": False,
        "checked_on": None,
        "checked_version": None,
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
