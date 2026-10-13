# Allow PC Helper in your antivirus

PC Helper is Orbit's software on each PC: the Zabbix agent, the MeshCentral agent (remote help), Orbit's PowerShell
collectors and updater (scheduled tasks as SYSTEM) and the Orbit icon near the clock (`Orbit.exe`). Orbit's programs are
not code-signed yet, and PC Helper does things an antivirus watches closely (remote control, scripts run as SYSTEM,
reading who is signed in). So an antivirus can stop or quarantine a PC Helper file by mistake (a "false positive").

This guide is for IT. It covers what Orbit does by itself, the steps per antivirus, how to report a false detection to
the antivirus maker, and a checklist for every Orbit release. Orbit only uses legitimate, documented settings: it never
turns an antivirus, Tamper Protection or SmartScreen off, never hides itself, and never changes another antivirus.

## What Orbit does by itself

**At install (Orbit Setup or `Install-Orbit.ps1`, as administrator):**

- Adds exactly these folders to Windows Security's allowed list (Microsoft Defender exclusions, `Add-MpPreference
  -ExclusionPath`), before Orbit's files are copied:

  | Folder | Why |
  |---|---|
  | `C:\Program Files\Orbit` | Orbit's scripts, updater, `Orbit.exe` and `Orbit-Setup.exe` |
  | `C:\ProgramData\Orbit\cache` | the small programs Orbit's collectors compile once (SYSTEM and administrators only) |
  | `C:\ProgramData\Orbit\update` | where Orbit downloads and checks its signed updates (SYSTEM and administrators only) |
  | `C:\Program Files\Mesh Agent` | the MeshCentral agent (remote help); the folder its service runs from |

  Never the whole `C:\ProgramData\Orbit` (its `idle\` and `clip\` folders let normal users create files, which would give
  them a place the antivirus does not scan), never `powershell.exe` or any other program, never a file type. A folder
  that normal users can write into is refused (the install log says so).
- Checks afterwards that each folder really is on the list. With Tamper Protection or a policy, Windows can make the
  change "appear to succeed" without keeping it. Then the install log says
  `Windows Security: Orbit's folders could NOT be added (...)`, the install goes on, and the dashboard shows it.
- Writes what happened to `C:\ProgramData\Orbit\defender.json` (administrators only).
- Notes other antivirus programs (Windows Security Center) and, in Orbit Setup, shows the page **Allow PC Helper in your
  antivirus** with the steps below, a picture, the folders and a **Copy the folder path** button. The page never blocks:
  **I did it** or **Skip**.

**Switching it off for a PC:** untick **Add Orbit's folder to Windows Security's allowed list** on Orbit Setup's
Permissions page, or `Orbit-Setup.exe /quiet ... /defender-exclusion=no`, or `Install-Orbit.ps1 -NoDefenderExclusion`.
Orbit's earlier exclusions on that PC are then removed, and later automatic updates keep the choice.

**At uninstall (`Install-Orbit.cmd -Uninstall`):** removes exactly the exclusions Orbit added. An exclusion an
administrator made by hand is never touched.

**Automatic updates:** each update checks the exclusions again (and adds them when they are missing, unless the PC was
switched off).

## Where to see it in Orbit

- **Device page > Overview > Software & security:**
  - **Orbit allowed in Windows Security**: Yes / No / Blocked by policy / Off / Not in use (another antivirus is in
    charge) / Unknown (Windows hides the list).
  - **Other antivirus**: the other antivirus programs on the PC, with a pointer to this guide.
  - **Antivirus acted on Orbit**: the newest time Windows Security found or quarantined an Orbit file (threat name,
    action, file path).
- **Alerts tab:** rule **Antivirus acted on an Orbit file** ("Antivirus acted on an Orbit file on PC-NAME"). It opens on
  a new detection, counts newer ones, and closes by itself after 7 days without one. A person who closes it is not asked
  again for the same detection. Rules dialog: switch it off or change its severity like any other rule.
- The data comes from the agent item `orbit.antivirus` (every 10 minutes): Defender events 1116 / 1117 (and 5007 when
  an Orbit exclusion was added or removed) of the last 30 days that name an Orbit file. File names, paths, threat names
  and times only, never a file's contents. It needs the agent with this check and the re-imported Windows template.

## The folders to allow

```
C:\Program Files\Orbit
C:\ProgramData\Orbit\cache
C:\ProgramData\Orbit\update
C:\Program Files\Mesh Agent
```

Allow the folders with their subfolders. Never allow `powershell.exe`, `C:\Windows\Temp` or a whole drive.

## Steps per antivirus

Menus move between versions; if a step does not match, look for **Exclusions**, **Exceptions**, **Allowed** or
**Trusted** in the antivirus' settings. If the antivirus already quarantined an Orbit file, restore it first (see
"After a quarantine" below).

### Windows Security (Microsoft Defender)

On the PC (as an administrator):
1. Open **Windows Security** (Start, type Windows Security).
2. **Virus & threat protection** > **Manage settings** (under Virus & threat protection settings).
3. Scroll to **Exclusions** > **Add or remove exclusions** > **Yes**.
4. **Add an exclusion** > **Folder** > paste the folder path > **Select Folder**. Repeat for each folder.

When **Tamper Protection** refused it: the steps above still work for a local administrator on a PC that is not
managed by Intune or Configuration Manager. If they don't:

- **Group Policy** (also needed when the policy *Configure local administrator merge behavior for lists* is set to
  disabled, which makes Windows ignore exclusions made on the PC): Computer Configuration > Administrative Templates >
  Windows Components > Microsoft Defender Antivirus > **Exclusions** > **Path Exclusions** > Enabled > Show > add each
  folder with the value `0`.
- **Intune / Defender for Endpoint:** Endpoint security > Antivirus > a Microsoft Defender Antivirus exclusions policy
  with the folders.

Check on the PC (administrator PowerShell):

```powershell
(Get-MpPreference).ExclusionPath
& "$env:ProgramFiles\Windows Defender\MpCmdRun.exe" -CheckExclusion -path "C:\Program Files\Orbit"
Get-MpThreatDetection | Select-Object InitialDetectionTime, ThreatID, Resources   # what Defender did lately
```

### Quick Heal / Seqrite

1. Open **Quick Heal** (its icon near the clock).
2. **Files & Folders** > **Exclude Files & Folders** > **Add**.
3. Paste the folder path, tick the scans it offers (virus scan, behavior detection), **OK**.
4. **Save changes.**

Seqrite Endpoint Security (managed): in the Seqrite console, edit the PCs' policy > scan / exclusion settings > add the
folders, then apply the policy.

### K7

1. Open **K7** (its icon near the clock) > **Settings**.
2. **Antivirus and Antispyware** > **Scan Exclusions** (Exclusion List).
3. **Add** > **Folder** > paste the folder path, include subfolders.
4. **OK**, then **Apply**.

K7 Enterprise Security: add the folders to the exclusions in the K7 console policy.

### eScan

1. Open **eScan Protection Center**.
2. **File Anti-Virus** > **Settings** > **Exclude by folders/files**.
3. **Add** > paste the folder path, include subfolders.
4. **OK**, then **Apply**.

eScan Corporate: add the folders in the eScan management console policy.

### Kaspersky

1. Open **Kaspersky** > **Settings** (gear) > **Security settings**.
2. **Threats and Exclusions** > **Manage exclusions** > **Add**.
3. Browse to or paste the folder path, keep all protection components ticked.
4. **Add**, then **Save**.

Kaspersky Endpoint Security (Security Center): policy > General settings > Exclusions > **Trusted zone** > add the
folders as scan exclusions.

### Bitdefender

1. Open **Bitdefender** > **Protection** > **Antivirus** > **Open** > **Settings**.
2. **Manage exceptions** > **+ Add an exception**.
3. Paste the folder path and switch on the protections it lists (Antivirus, Online Threat Prevention, Advanced Threat
   Defense).
4. **Save.**

GravityZone: policy > Antimalware > Settings > **Custom exclusions** > add the folders.

### Symantec / Norton

Norton 360 / Norton AntiVirus:
1. **Settings** > **Antivirus** > **Scans and Risks**.
2. **Items to Exclude from Scans** > **Configure** > **Add folders**.
3. Paste the folder path, include subfolders. Do the same in **Items to Exclude from Auto-Protect, Script Control,
   SONAR and Download Intelligence Detection**.
4. **Apply.**

Symantec Endpoint Protection (managed): SEP Manager > Policies > **Exceptions** > Add > Windows Exceptions > **Folder**,
one per folder, for all scan types.

### Any other antivirus

1. Open the antivirus and find **Exclusions**, **Exceptions**, **Allowed list** or **Trusted**.
2. Add each folder above (with its subfolders). Folders only, never `powershell.exe`.
3. If it already put an Orbit file in quarantine, restore it and mark it as allowed.
4. Save. A managed antivirus: add the folders in its console policy.

## After a quarantine

1. Restore the file:
   - Windows Security > **Virus & threat protection** > **Protection history** > the entry > **Actions** > **Restore**
     (or **Allow on device**);
   - another antivirus: its **Quarantine** list > the Orbit file > **Restore** and **Add to exclusions**.
2. Allow the folders (above), so it does not happen again.
3. Repair PC Helper: wait for the next automatic update (every 15 minutes), or run the Orbit installer again as an
   administrator (Orbit Setup, or `Install-Orbit.cmd` from the installer zip). For the remote-help part, the device
   page's remote-control reason says what is missing.
4. Report the false detection to the antivirus maker (below), with the file. That fixes it for every PC.

## Report a false detection

Send the exact file (the one from the release, or the quarantined copy) and say it is a false positive of your own
company's IT software.

| Antivirus | Where |
|---|---|
| Microsoft Defender | https://www.microsoft.com/wdsi/filesubmission ; choose **Software developer**, sign in (a company account is handled first). The file is scanned at once; an analyst closes the case later (no promised time). A cleared detection is fixed for all Defender users. |
| Quick Heal / Seqrite | viruslab@quickheal.com (or a ticket on the Quick Heal support site) |
| K7 | reportfp@labs.k7computing.com |
| eScan | https://escanav.com/en/support/submit-false-positives.asp ; samples@escanav.com (at most 2 files per ticket) |
| Kaspersky | https://opentip.kaspersky.com/ ; newvirus@kaspersky.com |
| Bitdefender | https://www.bitdefender.com/business/support/en/77211-343054-resolving-legitimate-applications-detected-as-threats-by-bitdefender.html ; virus_submission@bitdefender.com |
| Symantec / Norton (Broadcom) | https://symsubmit.symantec.com ; https://knowledge.broadcom.com/external/article/173729/how-to-submit-false-positives-on-content.html |
| Others | the vendor contacts listed at https://docs.virustotal.com/docs/false-positive-contacts |

## Checklist for every Orbit release

Do this for each new agent release and each new Orbit Setup, before the rollout to all PCs:

1. **Microsoft, as a software developer** (https://www.microsoft.com/wdsi/filesubmission): submit
   - `Orbit-Setup-<version>.exe`,
   - `Orbit.exe` (from `agent\installer\bin\tray\`),
   - the update package `orbit-agent-<version>.zip` (Orbit's scripts),
   - the MeshCentral agent when it changed (`bin\meshagent*.exe`).
   Note: "Orbit, our company's own IT management tool; internal use only."
2. **The antivirus programs used in the offices** (Quick Heal / Seqrite, K7, eScan, ... see the dashboard's **Other
   antivirus** rows): submit the same files through the addresses above.
3. **Lab test:** install the release on a lab PC with Windows Security on (Tamper Protection on), and on one with each
   antivirus in use. Check the install log (`Windows Security: Orbit's folders are on the allowed list (checked)`), the
   device page (**Orbit allowed in Windows Security: Yes**) and that the Alerts tab has no **Antivirus acted on an Orbit
   file**.
4. **After the rollout:** watch the Alerts tab for a day. A new detection: restore, report (above) and allow.
5. Keep the reply / case numbers of the submissions with the release notes.

## The lasting fix: code signing

Signing Orbit's programs (and scripts) with a company code-signing certificate (OV, with a cloud or USB key) makes
Windows SmartScreen and Smart App Control trust them over time, and makes false detections rarer and faster to clear.
It is planned (T11, waiting for the purchase decision). Until then: the steps above, and on a web download of Orbit
Setup, Windows may show "Windows protected your PC": **More info** > **Run anyway** (only for the file from Orbit's own
page).
