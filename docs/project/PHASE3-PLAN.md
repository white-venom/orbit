# Orbit — Phase 3 plan: restrictions

*Draft 2026-10-01, for the user's choice. Nothing is built until the user picks the blocks and says "start". Phase 2 (live check + demo) finishes first. Updated 2026-10-06: website block list and allow list per PC or group added (§9a).*

Requirement 27: block USB, downloads and copy-paste "and other things", per group, with a compliance view. Agreed estimate: **2–3 weeks**.

## 1. Summary
| Item | Proposal |
|---|---|
| **Core (always)** | USB storage (with CD/DVD, phones as storage, autorun off), downloads (Chrome, Edge, Brave, Firefox), copy-paste and drives in RDP sessions (on the RDP servers and shared PCs), clipboard history / phone sync off |
| **Recommended extras** (small, high value for a broker) | Block named programs (AnyDesk, TeamViewer, torrent…), Wi-Fi to office networks only + no phone tethering / PC hotspot, block cloud drives and personal webmail, enforce screen lock (not on trading PCs) |
| **Added by the user (6 Oct)** | **Website block list and allow list, per PC or per group** in the browsers (§9a); the firewall's site categories for every app follow in Phase 4 |
| **Optional** (pick if wanted) | "Approved software only" (AppLocker allow-list, +3–4 days), print log, lock Control Panel / cmd / registry editor for users, Windows Firewall always on |
| **How** | No Active Directory needed. The Orbit agent (SYSTEM) writes Windows' own machine policies (registry) from a profile chosen on the dashboard, re-applies them, and reports the real state |
| **Safety** | Report-only first, pilot group first, trading PCs only outside market hours, one-click undo that restores the old values, unlocks that end on the PC even when it is offline |
| **Estimate** | About **16 working days (≈ 3 weeks)** for core + recommended extras; core only ≈ 13–14 days |
| **Needs from the user** | The blocks to use, the USB devices that must keep working, whether staff are local admins, Windows editions (§13) |

## 2. How Orbit applies a restriction without Active Directory
One mechanism for every block, so each new block is small.

1. **Profile on the dashboard** → the server sends each PC its *intent* only (e.g. `usb_storage: read_only`, `downloads: block_programs`), never registry paths or scripts.
2. **Agent 0.3.0** (new task `\Orbit\Orbit Policy`, SYSTEM, at startup, at every user sign-in and every 15 min) fetches the intent over the same pinned HTTPS and device identity the updater already uses (`device_key` + update identity, Orbit root CA). It checks the intent against a fixed list of known settings; unknown settings are ignored and reported.
3. **The agent owns the "how"**: each setting maps to fixed registry values / service start types / Wi-Fi filters written in signed agent code. A taken-over Orbit server can therefore only switch known restrictions on or off; it can't run code or write other keys.
4. **Before-values are kept** (`C:\ProgramData\Orbit\policy\`, admins only). Undo restores what was there before (also a policy the PC had of its own), not just "delete".
5. **Last policy is cached** on the PC: it keeps enforcing when Orbit is unreachable. An unlock carries its end time, so it ends on the PC's clock even offline.
6. **Report:** new read-only Zabbix item `orbit.policy` (every 5 min; added to the agent's key allow-list) reads the *actual* values and sends required vs actual per setting, policy version, restart pending, "not supported on this edition", errors, active unlocks.
7. **Drift:** a value changed on the PC shows within 5 min and is put back within 15 min. If it keeps flipping (a local admin, or a local Group Policy fighting it) the state becomes "Conflict".
8. **"Apply now":** for PCs online in MeshCentral, a control job starts the policy task at once (Phase 2 job system, step-up, audit). Others apply at their next run or at startup.

Why machine policies under `HKLM\SOFTWARE\Policies\…`: they work on a WORKGROUP PC without a domain, standard users can't change them, Windows and the browsers read them the same way as a domain GPO, and Windows already has a matching setting for almost every block.

## 3. Groups, exceptions and unlocks
- **Profiles:** named sets of settings, each setting **Off / Report only / Enforce**. Super admins edit profiles (like the script library: they reach every PC).
- **Assignment:** default for everyone → branch → room → device; the most specific wins. RDP servers and shared PCs get an RDP profile by type.
- **Exceptions:** per device and setting (e.g. "this KYC PC may use company pendrives"), with a note and who set it.
- **Unlock for a time:** device page → "Unlock USB storage for 30 min / 2 h / until 20:00"; reason required; step-up; audited; countdown on the page; ends by itself on the PC. Optional (+0.5 day): the tray icon shows "USB unlocked until 14:30" and has "Ask IT for USB access" that lands on the dashboard.
- **Emergency pause:** super admin, step-up: all restrictions off everywhere (online PCs at once through a job, the rest within 15 min).
- **New rights** (Staff page, own toggle each): `restrictions.view`, `restrictions.assign` (manage scope, step-up), `restrictions.unlock` (step-up, reason).

Example profiles (proposal, to be confirmed):

| Profile | USB storage | Phones as storage | Downloads | Remote tools | Wi-Fi | Screen lock |
|---|---|---|---|---|---|---|
| IT (open) | Allowed | Allowed | Block malware | Report only | Any | 15 min |
| Standard office | Read only | Blocked | Block programs | Blocked | Office only | 10 min |
| Back office / KYC | Company pendrives | Blocked | Block programs, uploads allowed | Blocked | Office only | 10 min |
| Dealer desk (Trading PC) | Blocked | Blocked | Block all | Blocked | Office only | Off or 30 min |
| RDP servers / shared PCs | Blocked | Blocked | Block programs | Blocked | — | as now |

## 4. Core block: USB storage
**What keeps working in every mode:** keyboards, mice, headsets, printers, scanners, fingerprint (KYC) scanners, **DSC / crypto tokens** (smart-card readers) and **licence dongles** (HID or vendor class). The settings below act only on *storage* device classes. Orbit does **not** use "block all USB devices except a list", because Microsoft itself warns that it can lock out keyboards and mice ([MS](https://learn.microsoft.com/en-us/windows/client-management/client-tools/manage-device-installation-with-group-policy)).

**Modes** (key `HKLM\SOFTWARE\Policies\Microsoft\Windows\RemovableStorageDevices\<class>`, DWORD 1 = deny; [MS](https://learn.microsoft.com/en-us/windows/client-management/mdm/policy-csp-admx-removablestorage)):

| Mode | Values written (Removable Disks class `{53f5630d-b6bf-11d0-94f2-00a0c91efb8b}`) |
|---|---|
| Allowed | nothing (today; plug-ins are already logged by agent 0.2.4) |
| No programs from pendrives | `Deny_Execute` |
| Read only | `Deny_Write` + `Deny_Execute` |
| Company pendrives only | read only for all others; write allowed only on BitLocker-encrypted pendrives stamped with the firm's ID: `HKLM\SYSTEM\CurrentControlSet\Policies\Microsoft\FVE\RDVDenyWriteAccess` = 1 with "deny write to devices configured in another organization" + the firm's identification field ([MS](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/configure)) |
| Blocked | `Deny_Read` + `Deny_Write` + `Deny_Execute` |

Bundled with any mode except Allowed: **CD/DVD** `{53f56308-b6bf-11d0-94f2-00a0c91efb8b}` and **phones / cameras (WPD, MTP)** `{6AC27878-A6FA-4155-BA85-F98F491D4F33}` (plus the second WPD key the Windows template writes; checked in the lab) `Deny_Read` + `Deny_Write`, so a phone still charges but shows no files; **AutoPlay/autorun off** (`…\Policies\Explorer\NoDriveTypeAutoRun` = 255, `NoAutorun` = 1). Each can be switched apart in the profile.

**Allow-listed pendrives:**
- **Recommended: company pendrives.** IT encrypts approved pendrives with BitLocker To Go once (on a Pro PC); every PC allows writing only to those. No serial lists, works with cheap pendrives, and a lost pendrive is encrypted. Cost: users type the pendrive's password when they plug it in.
- **By serial (only a few named devices):** Windows' device-installation rules with "layered order" (prevent USB disks `USBSTOR\Disk`/`USBSTOR\RAW`, allow listed device instance IDs; [MS scenario 5](https://learn.microsoft.com/en-us/windows/client-management/client-tools/manage-device-installation-with-group-policy)). Issues: many cheap pendrives have no real serial (Windows makes one up per port), USB 3 "UASP" disks show up as `SCSI\Disk`, and the rule acts at install time. Workaround: use it only for a short list of tested devices; everything else goes through company pendrives or a time-limited unlock.

**Takes effect:** Microsoft says a changed access right takes full effect after a restart unless a forced reboot is set ([MS](https://learn.microsoft.com/en-us/windows/client-management/mdm/policy-csp-admx-removablestorage)). Orbit never forces one: the state shows "Restart pending" until the next restart (nightly power schedules from Phase 2, or a restart through the power rules). The lab checks whether a re-plug is already enough.

**Undo:** the agent restores the before-values. **Check:** `orbit.policy` reads the values back; with the block on, the existing USB plug-in events become "USB drive blocked: SanDisk 32 GB" on the device's Events tab.

**Edition limit:** Microsoft lists these policies for Pro, Enterprise, Education and IoT Enterprise (Windows 10 2004+ with KB5005101, Windows 11), not Home. **Home workaround:** disable the USB storage drivers (`HKLM\SYSTEM\CurrentControlSet\Services\USBSTOR\Start` = 4, [KB823732](https://support.microsoft.com/kb/823732), and `UASPStor` for USB 3 disks): works on every edition, Blocked mode only (no read-only), at the next plug-in. **Since PC Helper 0.7.2 (22 Oct 2026) "Blocked" turns the drivers off on every edition**: a lab test showed the Removable Disks rules (and "Deny all") let a USB disk that reports itself as *fixed* (external hard disks, USB SSDs, some fast pendrives) read and write; with the drivers off it doesn't mount at all. Read-only and the other modes still cover removable-type drives only.

**Tokens to watch:** some DSC tokens also show a small CD drive holding their driver installer. With CD/DVD blocked, IT installs the driver once through a 30-minute unlock. Report-only mode lists every USB device present with its class, so the keep-working list is built from facts, not guesses.

## 5. Core block: downloads
| Browser | How | Values |
|---|---|---|
| **Chrome** | `HKLM\SOFTWARE\Policies\Google\Chrome\DownloadRestrictions` ([Google](https://support.google.com/chrome/a/answer/7579271)) | 1 = block dangerous files (exe, msi…) + malware, 3 = block all, 4 = block malware only |
| **Edge** | `HKLM\SOFTWARE\Policies\Microsoft\Edge\DownloadRestrictions`; applies without a browser restart ([MS](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/downloadrestrictions)) | same values |
| **Brave** | `HKLM\SOFTWARE\Policies\BraveSoftware\Brave` takes the same Chromium policies ([Brave](https://support.brave.app/hc/en-us/articles/360039248271)) | same values |
| **Firefox** | No "block downloads" policy exists ([Mozilla](https://mozilla.github.io/enterprise-admin-reference/reference/policies/)). Workaround: lock `DownloadDirectory` to a folder users can't write + `PromptForDownloadLocation` off (downloads fail), plus `AllowFileSelectionDialogs` off; or block Firefox in strict groups | lab-checked |
| **Others** (Opera, Yandex, UC…) | No dependable machine policies. Blocked as programs (§9 row "Named programs"); the compliance view flags an unmanaged browser | — |

- **Proposed default:** "block programs" (1) for everyone (contract notes, PDFs and Excel still download), "block all" (3) only for dealer desks or other strict groups.
- **Uploads:** `AllowFileSelectionDialogs` = 0 (Chrome/Edge/Firefox) stops the file picker, so no "Choose file" uploads, but also no "Save as". Strict groups only, because KYC and back-office staff upload documents to exchange / KRA portals.
- **Limits and workarounds:**
  - Chrome/Edge can't say "block downloads except from these sites". Groups that need downloads get "block programs", not "block all".
  - The download block doesn't cover "save this page" or "Save as PDF" ([MS](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/downloadrestrictions)).
  - Drag-and-drop uploads still work → site block list now, firewall web categories in Phase 4.
- **Takes effect:** at once in Edge, at the next browser start in the others (the lab confirms).
- **Check:** the agent reads the values back and lists the installed browsers.
- **Edition limit:** none (all editions). The few Chrome policies that need a domain-joined PC (e.g. start page) aren't used here. The lab confirms the download policies on a WORKGROUP PC before the pilot.

## 6. Core block: copy-paste
**In RDP sessions (reliable, set on the server):** `HKLM\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services` on each RDP server and shared PC:

| Value | Effect |
|---|---|
| `fDisableClip` = 1 | No clipboard between branch PC and server, either way (every Windows Server version) |
| `SCClipLevel` / `CSClipLevel` (0 off, 1 text, 2 + images, 3 + RTF, 4 + HTML) | **Per direction**, e.g. text may go *into* the server (`CSClipLevel` = 1), nothing comes *out* (`SCClipLevel` = 0). Needs Windows Server 2022 with the 2024-07 update (KB5040437) or later; Microsoft says restart the server after setting it ([MS](https://learn.microsoft.com/en-us/azure/virtual-desktop/clipboard-transfer-direction-data-types)) |
| `fDisableCdm` = 1 | No branch-PC drives inside the session: the main way files leave a server ([STIG](https://stigaview.com/products/winserv2022/v1r5/WN22-CC-000350)) |
| `fDisablePNPRedir` = 1 | No phones / cameras passed into the session |
| `fDisableCpm` = 1 (optional) | No branch printers in the session: only if nobody prints from the servers |
| Smart cards: **left on** | DSC tokens used inside RDP sessions keep working |

- **Takes effect:** new connections at once, open sessions after they reconnect, the per-direction levels after a server restart. All changes on RDP hosts are held until after hours. Restarts go through the Phase 2 power rules (no restart while users are logged in).
- **Per user (optional):** the same `SCClipLevel` / `CSClipLevel` exist per user (the stricter wins), so dealers and back office on one server can differ. The agent writes them into the user's profile at sign-in; admins are exempt.
- **`.rdp` files:** branch PCs' files can carry `redirectclipboard:i:0` / `drivestoredirect:s:` to match, but a user can edit them, so the server setting is the real control.

**Inside one PC (weak, said honestly):**
- **The issue:** Windows has no setting that turns off copy-paste inside a session. Excel, the trading front end and the browser all share one clipboard.
- **What Orbit sets:** clipboard history and phone/cloud clipboard sync off (`HKLM\SOFTWARE\Policies\Microsoft\Windows\System\AllowClipboardHistory` = 0, `AllowCrossDeviceClipboard` = 0, Windows 10 1809+).
- **Not recommended:** the session helper emptying the clipboard on a timer, or while a named app is in front. It breaks normal Excel work and is easy to get around. It could be a one-app experiment if asked.
- **Content-aware DLP** (e.g. Microsoft Purview Endpoint DLP) needs Microsoft 365 E5-level licences and cloud enrolment: out of scope.
- **The workaround that works:** close the exits copied data would take: USB, phones, uploads, cloud drives, webmail, RDP clipboard/drives, remote tools, printing (log).

## 7. Windows editions and versions
Orbit already knows each PC's Windows edition and build from its inventory. The compliance view shows "Not supported on Home" instead of a false OK.

| Setting | Home | Pro | Enterprise / Education / LTSC | Windows Server |
|---|---|---|---|---|
| USB / CD / phone storage policies | ✗ → driver fallback (block only) | ✓ | ✓ | ✓ |
| Company pendrives (BitLocker To Go write rule) | ✗ (can't make them; lab checks whether reading works) | ✓ | ✓ | ✓ |
| Browser policies | ✓ | ✓ | ✓ | ✓ |
| RDP clipboard / drives | — | — | — | ✓ (per direction: 2022 + KB5040437) |
| AppLocker (named programs, Store apps, approved software) | lab check | ✓ since the Sept 2022 updates removed the edition check (Windows 10 2004+, Windows 11; [KB5024351](https://support.microsoft.com/help/5024351)) | ✓ | ✓ |
| Turn off Microsoft Store by policy | ✗ | ✗ (only Enterprise/Education; [MS](https://learn.microsoft.com/en-us/troubleshoot/windows-client/group-policy/cannot-disable-microsoft-store)) → AppLocker rule | ✓ | — |
| Wi-Fi filters (`netsh wlan add filter`) | ✓ | ✓ | ✓ | ✓ |

Home PCs that need full control: upgrade to Pro (a licence key, no reinstall) or accept the fallback.

## 8. Who can get around it
| Way around | Who | How much it matters | Orbit's answer |
|---|---|---|---|
| Change the registry, stop or uninstall the agent | Local admins only | **High if staff are admins** | Puts values back in ≤ 15 min, "Drift" / "Conflict" events, "agent silent" and the Phase 2b local-admin list. **Real fix:** staff as standard users (a script job per group; IT keeps one admin account) |
| Portable browser or tool from the internet | Anyone | Medium | "Block programs" downloads; named-program blocks; optional approved-software list |
| Browser without policies | Anyone who can install per user | Medium | Flagged in compliance; blocked by name |
| Drag-and-drop upload to a website | Anyone | Medium | Upload/webmail site list now; firewall categories in Phase 4 |
| Remote tool (AnyDesk…) to move files | Anyone | High | Named-program block + the risky-software alert Orbit already has |
| Photo of the screen with a phone | Anyone | Can't be stopped by software | Office rules; screen lock |
| Boot the PC from a USB stick | Someone at the PC | Low | BIOS password, set by hand (Orbit never touches the BIOS) |
| Local Group Policy fighting Orbit's value | Admin | Low | Shown as "Conflict" |

## 9. Other blocks to choose from (still an open question)
Effort = working days on top of the engine. Risk = chance of breaking someone's work.

| # | Block | Value for a broker | How Orbit enforces it | Days | Risk |
|---|---|---|---|---|---|
| 1 | CD/DVD | Low–medium | Storage class policy (§4) | 0.25 | Low (token driver CDs: unlock) |
| 2 | Phones as storage ("charging only") | **High** | WPD class policy (§4) | 0.25 | Low (KYC photos from phones: exception) |
| 3 | Named programs: AnyDesk, TeamViewer, UltraViewer, RustDesk, torrent, games | **High** (remote tools are a common fraud path) | AppLocker deny rules by publisher / name; without AppLocker (Home, old Windows 10) the agent closes the program within seconds and reports it; uninstall via the Phase 2 script library | 1 | Low (IT uses MeshCentral) |
| 4 | Wi-Fi only to office networks (no phone hotspot, no neighbour Wi-Fi) | **High** on Wi-Fi PCs / laptops (a dealer PC on the trading LAN plus a phone's internet is a hole) | `netsh wlan add filter permission=allow ssid=<office SSID> networktype=infrastructure` per office network, then `permission=denyall networktype=infrastructure` ([MS](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/netsh-wlan)); Orbit already reports the SSID | 0.5 | Medium (wrong SSID list = no Wi-Fi; report-only first) |
| 5 | Phone USB tethering, PC's own hotspot / connection sharing | Medium–high (same hole) | Device-installation rule for phone-type USB network adapters (RNDIS/NCM); services `icssvc` and `SharedAccess` disabled | 0.5 | Low–medium (USB-Ethernet dongles: lab check) |
| 6 | Cloud drives and personal webmail | **High** (likeliest leak path) | OneDrive sync off (`…\Policies\Microsoft\Windows\OneDrive\DisableFileSyncNGSC` = 1); Google Drive / Dropbox apps by name (row 3); site list in browsers (`URLBlocklist`, Firefox `WebsiteFilter`) | 0.5 | Medium (sites some teams need: per-group list) |
| 7 | Screen lock enforced | High for the SEBI audit (Phase 2b already measures it) | `InactivityTimeoutSecs` machine policy | 0.25 | Medium on dealer desks → off or long there |
| 8 | Bluetooth file transfer | Medium | Block only "send/receive files" (AppLocker rule on `fsquirt.exe`), or Bluetooth off on desktops that don't need it | 0.5 | Low (adapter off: BT headsets/mice stop) |
| 9 | Store apps and per-user installs ("approved software only") | High, but the biggest job | AppLocker: allow Windows, Program Files and approved publishers; block EXEs from user folders and Store apps; **audit mode** first ("would be blocked" events) | 3–4 | **High** if a trading app runs from a user-writable folder (audit finds them first) |
| 10 | Printing | Medium (client data on paper) | Recommended: **print log** (who printed which document, pages, printer, from the PrintService log the agent turns on). Block: spooler off on PCs that never print. Watermarks need third-party print software (not planned) | 0.5–1 | Spooler off also stops "Print to PDF" |
| 11 | Control Panel / Settings, registry editor, cmd, PowerShell for users | Medium (useful only once staff are standard users) | User policies written into each profile at sign-in (`NoControlPanel`, `DisableRegistryTools`, `DisableCMD` = 2 so batch files still run); PowerShell by AppLocker for non-admins; admins exempt | 1.5 | Medium (some apps open printer settings or run scripts) |
| 12 | Changing date and time | Medium (trade and audit logs) | Standard users already can't change the clock, only the time zone. Orbit sets India time, alerts on clock changes from the System log; admins can't be stopped | 0.5 | Low |
| 13 | Windows Firewall always on | Medium (Phase 2b already reports it) | `…\Policies\Microsoft\WindowsFirewall\<profile>\EnableFirewall` = 1 | 0.25 | **High on trading PCs** (market-data feeds may need inbound traffic): office PCs only |
| 14 | Screen capture tools | Low (a phone camera beats it) | AppLocker rules for Snipping Tool / recorders. The PrtSc key can't be switched off by a policy (a key remap needs a restart) | 0.5 | Low |
| 15 | Websites in general | Medium–high | **Chosen by the user (6 Oct): browser block list / allow list per PC or group, §9a.** The firewall's categories for every app in Phase 4 | 1–1.5 | Medium |

**Recommended set:** 1, 2, 3, 4, 5, 6, 7 (≈ 3.25 days; 1–2 are part of the USB core step) **+ 15 (§9a, the user's choice)**. **Optional:** 9 (+3–4 days, ≈ 4 weeks in total), 10, 11 (after staff become standard users), 12, 13 (office PCs), 8, 14.

### 9a. Website block list and allow list, per PC or per group (added 2026-10-06, the user)
**What the admin gets:** in a restriction profile, a **Websites** setting with three modes, and the profile (or a device exception) decides which PCs it covers:
- **Off:** no change.
- **Block list:** these sites never open (e.g. `youtube.com`, `*.facebook.com`, torrent sites); everything else works.
- **Allow only:** only these sites open; every other site is blocked (for strict desks, e.g. a back-office PC that needs only the broker's back-office portal and the exchange sites).

**Per PC:** a device exception adds sites to, or removes sites from, its group's list (for example one dealer who may open a news site). The device page shows the effective list for that PC.

**How Orbit enforces it** (the same engine as the other blocks; machine policies the browsers read, no Active Directory needed):
| Browser | Block list | Allow only |
|---|---|---|
| Chrome | `HKLM\SOFTWARE\Policies\Google\Chrome\URLBlocklist\1..n` | `URLBlocklist\1` = `*` + `URLAllowlist\1..n` |
| Edge | `…\Policies\Microsoft\Edge\URLBlocklist` | `URLBlocklist` = `*` + `URLAllowlist` |
| Brave | `…\Policies\BraveSoftware\Brave\URLBlocklist` | the same pair |
| Firefox | `…\Policies\Mozilla\Firefox\WebsiteFilter\Block` | `Block` = `<all_urls>` + `WebsiteFilter\Exceptions` |

- **Always allowed**, whatever the list says: Orbit itself (`orbit`, `mesh.orbit`) and the sites the admin marks as "never block" (the brokers' and exchanges' portals); Orbit refuses an allow-only list that would cut a Trading PC off from them.
- **Format:** one site per line (`site.com` covers its subdomains; `*.site.com`, a full address, or a path where needed); checked on save; at most 1,000 entries (Chrome's limit).
- **States and compliance:** like every setting (OK / drift / report only); report-only shows the list that *would* apply. Browsers don't log blocked visits, so "blocked attempts per PC" comes from the firewall's web filter logs (Phase 4, syslog) where available.
- **Trading PCs:** a stricter list waits for the change window (§11), like other stricter changes; loosening goes at once.

**Limits (said in the UI):**
- Covers Chrome, Edge, Brave and Firefox. Other browsers (Opera, portable copies) are blocked by name (row 3) or by "approved software only" (row 9).
- Apps that aren't browsers aren't covered: that is the firewall's job (Phase 4: "Block site" and site categories, every app and device; categories need a FortiGuard / Sophos Web Protection licence).
- A local admin on the PC could remove the policy (as with every block; the local-admin question in §13).
- Works on and off the office network, because it sits on the PC.

**Contract:** a new setting `websites` (mode off / report / enforce; `list_mode` block / allow; `sites` list; `always_allow` list) in `docs/policy-contract.md` and the agent engine's fixed setting map (the build session owns both files).

**Days:** about 1–1.5 (engine setting + profile and device-exception UI + tests), inside step 5 below.

## 10. Compliance view
- **New page Control → Restrictions:**
  - **Profiles** (super admins).
  - **Assignments** (the branch → room → device tree with each one's effective profile).
  - **Compliance:** per device and per group; required vs actual for each setting, state, last checked; filters by state, branch, room, profile.
  - **Unlocks:** active and history.
  - **Blocked activity:** USB drives blocked or "would be blocked", programs blocked.
- **States:** OK · Drift · Conflict · Restart pending · Waiting for window · Report only · Unlocked until 14:30 · Not supported (edition) · Not reported (agent older than 0.3.0) · Error.
- **Device page:** a "Restrictions" card with the same table, the unlock button and the drift history.
- **Security page:** one tile "Restrictions: 142 of 150 PCs compliant" and issues of kind `restriction_drift` in the issue list, each linking to the device.
- **Events:** `restriction_drift` (warning; critical after 3 in 24 h or when the agent goes silent after one), `restriction_unlocked` (info), `usb_blocked` (info). Phase 5 sends them as alerts.
- **Compliance report (Excel, Phase 2b):**
  - Summary rows: compliant / drift / not supported.
  - New sheet **Restrictions:** device, branch → room, profile, each setting required / actual / state, last checked.
  - New sheet **Unlocks:** who, what, when, why, how long: evidence for the SEBI cyber audit.
  - Same `reports.compliance` right and scope rules.

## 11. Rollout safety
1. **Lab first:** the two lab VMs (Windows 11 IoT Enterprise LTSC) plus **one real Pro PC**. Edition behaviour differs, so the VMs alone aren't enough.
2. **Report only** for at least a week on the pilot (IT room): nothing changes; Orbit shows what *would* change, which USB devices would be blocked, and AppLocker "would be blocked" events.
3. **Pilot enforce → one department → everyone**, the usual order.
4. **Trading PCs** ("Trading PC" flag or trading network, same rule as power): a stricter change waits for the window: outside market hours (every segment, MCX until 23:30), never in the hour before the open; default weeknights 23:45–08:00 and weekends, editable. Loosening (undo, unlock) goes at once.
5. **RDP servers / shared PCs:** changes after hours. Restarts go through the power rules.
6. **One-click undo** per device, group, profile, or everything (emergency pause). The agent restores the before-values. Uninstalling the agent also restores them, which is why the local-admin question matters.
7. **Offline:** the PC keeps its last policy; changes arrive at its next start; unlocks end on its own clock; the view shows "last checked 3 days ago".
8. **Audit:** every profile change, assignment, unlock, apply-now and pause, with the reason, as in Phase 2.

## 12. Steps and days
Days are working days with parallel helpers, as in Phase 2. Steps 2–4 can run side by side once step 1's intent format is fixed.

| # | Step | What | Days |
|---|---|---|---|
| 0 | Answers + lab | The user's answers (§13); lab VMs, one Pro PC | 0.5 |
| 1 | Agent policy engine (**agent 0.3.0**) | Policy task, intent fetch over the updater's channel, fixed setting map, before-values and undo, local unlock expiry, window guard, `orbit.policy` item, tests, signed release | 3 |
| 2 | Backend + dashboard | Profiles, assignment, exceptions, unlocks, pause, rights, step-up, audit, window rule, "Apply now" job; migration `0016` | 3 |
| 3 | Core blocks | USB storage modes + CD/DVD + phones + autorun (1.25), downloads (0.75), RDP clipboard/drives (0.75), clipboard history (0.25) | 3 |
| 4 | Compliance view | Restrictions page, device card, Security tile, events, Excel sheets | 2 |
| 5 | Recommended extras | Rows 3–7 of §9 (rows 1–2 come with step 3), **plus website block / allow lists per PC or group (§9a, added 6 Oct)** | 2.75 + 1–1.5 |
| 6 | Tests, lab, pilot, demo | Full suites, lab checks, report-only pilot (calendar week runs alongside), enforce on the pilot, Phase 3 demo | 2 |
| | **Total** | | **≈ 16 (≈ 3 weeks)**, plus 1–1.5 for the website lists |
| opt | Approved software only (AppLocker allow-list) | §9 row 9 | +3–4 |
| opt | Print log · user tools lockdown · tray "Ask IT for USB access" | §9 rows 10, 11; §3 | +0.5 · +1.5 · +0.5 |

**Dependencies:**
- Phase 2 live check and demo done first.
- Every PC on an agent with the updater (0.2.0+) to receive 0.3.0. The trader PC still runs 0.1.0 and needs its admin reinstall first.
- MeshCentral link, only for "Apply now".
- The user's answers.

## 13. Questions for the user
If the user says "start" without answers, the suggested default in brackets is built and can be changed later in the dashboard.

1. **Which extra blocks?** Tick rows of §9. *(Default: the recommended set 1–7.)*
2. **USB devices that must keep working:**
   - DSC token brands (ePass2003, ProxKey, mToken, HyperPKI…)
   - trading software that uses a USB dongle (ODIN, NEST, others?)
   - fingerprint / KYC scanners, printers, scanners
   - *(Default: all non-storage devices keep working; report-only lists them.)*
3. **Who needs pendrives**, and is "company pendrives (encrypted)" OK for them? *(Default: read only for most; company pendrives for back office / KYC; blocked on dealer desks.)*
4. **Are staff local admins?** May Orbit make them standard users, group by group, with one IT admin account kept? *(Default: no change; drift is reported.)*
5. **Windows editions:** any Home PCs? Orbit's inventory will show it; the user confirms upgrades. Also the Windows Server version of the 20 RDP servers (per-direction clipboard needs 2022 + KB5040437).
6. **Downloads:** block all, or only programs? Which teams upload files (KYC, back office)? Which browsers are used? *(Default: block programs for all, block all on dealer desks.)*
7. **RDP servers:**
   - May text be pasted *into* the servers?
   - May anything be copied *out*?
   - Do branch staff print from the servers to branch printers?
   - Are DSC tokens used inside RDP sessions?
   - *(Default: text in, nothing out, no drives, printers and smart cards kept.)*
8. **Unlocks:** who may unlock, and for how long at most? *(Default: super admins + staff with `restrictions.unlock`, at most 4 hours.)*
9. **Pilot group** and report-only length. *(Default: IT room, one week.)*
10. **Change window for trading PCs.** *(Default: weeknights 23:45–08:00 and weekends.)*

## Sources
Microsoft: [Removable Storage Access policies](https://learn.microsoft.com/en-us/windows/client-management/mdm/policy-csp-admx-removablestorage) · [Device installation restrictions](https://learn.microsoft.com/en-us/windows/client-management/client-tools/manage-device-installation-with-group-policy) · [BitLocker removable drive policies](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/configure) · [USBSTOR Start = 4 (KB823732)](https://support.microsoft.com/kb/823732) · [RDP clipboard direction](https://learn.microsoft.com/en-us/azure/virtual-desktop/clipboard-transfer-direction-data-types) · [Edge DownloadRestrictions](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/downloadrestrictions) · [AppLocker edition checks removed (KB5024351)](https://support.microsoft.com/help/5024351) · [Store policy on Pro](https://learn.microsoft.com/en-us/troubleshoot/windows-client/group-policy/cannot-disable-microsoft-store) · [netsh wlan](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/netsh-wlan). Others: [Chrome download restrictions](https://support.google.com/chrome/a/answer/7579271) · [Firefox policies](https://mozilla.github.io/enterprise-admin-reference/reference/policies/) · [Brave group policy](https://support.brave.app/hc/en-us/articles/360039248271) · [Drive redirection STIG](https://stigaview.com/products/winserv2022/v1r5/WN22-CC-000350).
