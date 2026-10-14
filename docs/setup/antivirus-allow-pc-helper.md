# Allow PC Helper in your antivirus

PC Helper is Orbit's software on each PC: the Zabbix agent, the MeshCentral agent (remote help), Orbit's PowerShell
collectors and updater (scheduled tasks as SYSTEM) and the Orbit icon near the clock (`Orbit.exe`). Orbit's programs are
not code-signed (no certificate for now), and PC Helper does things an antivirus watches closely (remote control,
scripts run as SYSTEM, reading who is signed in). So an antivirus can stop or quarantine a PC Helper file by mistake (a
"false positive").

This guide is for IT. It covers what Orbit does by itself, the steps per antivirus, how to report a false detection to
the antivirus maker, and a checklist for every Orbit release. Orbit only uses legitimate, documented settings: it never
turns an antivirus, Tamper Protection or SmartScreen off, never hides itself, and never changes another antivirus.

## What Orbit does by itself

**At install (Orbit Setup or `Install-Orbit.ps1`, as administrator):**

- Adds these folders to Windows Security's allowed list (Microsoft Defender exclusions, `Add-MpPreference
  -ExclusionPath`), before Orbit's files are copied:

  | Folder | Why |
  |---|---|
  | `C:\Program Files\Orbit` | Orbit's scripts, updater, `Orbit.exe` and `Orbit-Setup.exe` |
  | `C:\ProgramData\Orbit\cache` | the small programs Orbit's collectors compile once (SYSTEM and administrators only) |
  | `C:\ProgramData\Orbit\update` | where Orbit downloads and checks its signed updates (SYSTEM and administrators only) |
  | `C:\Program Files\Mesh Agent` | the MeshCentral agent (remote help), **only when it is Orbit's**: its `MeshAgent.msh` names Orbit's server (`mesh.orbit` or an Orbit address). Another MeshCentral agent on the PC (another company's, or one nobody knows) is never added; the install log says so. On a first install it is added right after Orbit installs it. |

  Never the whole `C:\ProgramData\Orbit` (its `idle\` and `clip\` folders let normal users create files, which would give
  them a place the antivirus does not scan), never `%LOCALAPPDATA%\Orbit`, never `powershell.exe` or any other program,
  never a file type. Never a drive, Windows, or the Program Files / ProgramData / Users folders themselves.
- Adds a folder only when it is safe: its owner is not a normal user, and no normal user can create, change or delete
  files in it or in a subfolder, and it is not a link. A folder that is not safe is refused (the install log says which
  and why). Every install and every automatic update checks again and **takes off** an Orbit exclusion whose folder is
  no longer safe; the dashboard also shows it (**Unsafe folder**) until then.
- Checks afterwards with Defender itself (`MpCmdRun -CheckExclusion`, else the exclusion list) that each folder really
  is excluded. With Tamper Protection or a policy, Windows can make the change "appear to succeed" without keeping it;
  when the policy *Configure local administrator merge behavior for lists* is off, Defender ignores exclusions made on
  the PC, and Orbit says **Blocked by policy**, never Yes. Then the install log says
  `Windows Security: Orbit's folders could NOT be added (...)`, the install goes on, and the dashboard shows it.
- Writes what happened to `C:\ProgramData\Orbit\defender.json` (administrators only).
- Notes other antivirus programs (Windows Security Center) and, in Orbit Setup, shows the page **Allow PC Helper in your
  antivirus** with the steps below, the safe folders (never a refused one) and a **Copy the folder path** button (a
  picture of where to click once real screenshots are added). The page never blocks: **I did it** or **Skip**.

**Switching it off for a PC:** untick **Add Orbit's folders to Windows Security's allowed list** on Orbit Setup's
Permissions page, or `Orbit-Setup.exe /quiet ... /defender-exclusion=no`, or `Install-Orbit.ps1 -NoDefenderExclusion`
(or `NoDefenderExclusion = $true` in `Install-Orbit.settings.psd1`). Orbit's earlier exclusions on that PC are then
removed, and later automatic updates keep the choice. This is the only way to keep them off: **an Orbit exclusion
removed by hand in Windows Security comes back at the next agent update** while the PC is not switched off.

**At uninstall (`Install-Orbit.cmd -Uninstall`):** removes Orbit's exclusions: the ones `defender.json` names, and
Orbit's fixed folders (`C:\Program Files\Orbit`, `C:\ProgramData\Orbit\cache` and `\update`) also when that file is
gone. Exclusions of other folders are never touched. If an administrator added one of Orbit's folders by hand as well,
it is the same entry and goes too. Uninstall with this or a newer package (an older one doesn't know about the
exclusions). When Windows refuses the removal, the install log names the folders to remove by hand.

**Automatic updates:** each update checks the exclusions again: adds missing ones (unless the PC was switched off) and
takes off unsafe ones.

## Where to see it in Orbit

- **Device page > Overview > Software & security:**
  - **Orbit allowed in Windows Security**: Yes / No / Blocked by policy / Blocked (Tamper Protection or access denied) /
    Off / Not in use (another antivirus is in charge) / Unknown (Defender could not confirm every folder) / **Unsafe
    folder** (an allowed folder became writable by normal users: check who changed it; the next update takes it off).
  - **Other antivirus**: the other antivirus programs on the PC, with a pointer to this guide.
  - **Antivirus acted on Orbit**: the newest time Windows Security found or quarantined an Orbit file (threat name,
    action, file path).
- **Alerts tab:** rule **Antivirus acted on an Orbit file** ("Antivirus acted on an Orbit file on PC-NAME"). It opens on
  a new detection, counts newer ones, and closes by itself after 7 days without one. A person who closes it is not asked
  again for the same detection. Rules dialog: switch it off or change its severity like any other rule.
- The data comes from the agent item `orbit.antivirus` (every 10 minutes): Defender events 1116 / 1117 (and 5007 when
  an Orbit exclusion was added or removed) of the last 30 days for a file **inside Orbit's own folders** (a file named
  like an Orbit program elsewhere, e.g. a `MeshAgent.exe` in Downloads, is not Orbit's and is not reported as such).
  File names, paths, threat names and times only, never a file's contents; codes, passwords and tokens in a command line
  are masked. It needs the agent with this check and the re-imported Windows template.

## The folders to allow

```
C:\Program Files\Orbit
C:\ProgramData\Orbit\cache
C:\ProgramData\Orbit\update
C:\Program Files\Mesh Agent        (only when it is Orbit's MeshCentral agent: its MeshAgent.msh names mesh.orbit)
```

Allow the folders with their subfolders, and only these. Never allow the whole `C:\ProgramData\Orbit`,
`%LOCALAPPDATA%\Orbit`, `C:\Windows\Temp`, a whole drive, or a program or process (`powershell.exe`, `MeshAgent.exe`,
`zabbix_agent2.exe`, `Orbit.exe`): a process exclusion makes the antivirus skip every file that program opens. Orbit
Setup's page lists exactly the folders that are safe on that PC.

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

## Code signing

There is no code-signing certificate for now (decided 14 Oct 2026), so the steps above, the release checklist and the
false-positive reports are the whole solution at the moment. Signing Orbit's programs and scripts with a company
certificate (OV, with a cloud or USB key) would make Windows SmartScreen and Smart App Control trust them over time and
make false detections rarer and faster to clear, if it is bought later. On a web download of Orbit Setup, Windows may
show "Windows protected your PC": **More info** > **Run anyway** (only for the file from Orbit's own page).

The vendor steps above and the Setup page's steps still need checking on lab PCs with each antivirus (menus move between
versions), and the screenshots for Orbit Setup are still to be taken (`agent/setup/resources/antivirus/README.md`).
