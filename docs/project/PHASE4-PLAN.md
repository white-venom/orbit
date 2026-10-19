# Orbit — Phase 4 plan: firewall control

*Draft 2026-10-04, for the user's choice. Nothing is built until the user says "start".*

> **Moved up on 2026-10-06 (user):** firewall control no longer waits for Phase 3; it runs now, alongside it. The user adds the firewalls on the Firewalls page first (guide 04, "field by field"). Added to the scope the same day: a **read-only firewall panel** that shows each firewall's IPs and ports (§3.6), a **"Publish a server"** action for port-forwards (§3.7), and **PCs on other networks reaching Orbit** (§3.7, `PHASES.md` "Phase 4 moved up"). Found the same day: 192.168.5.1 is a FortiGate (Fortinet network card); its admin page didn't answer from 192.168.5.67 on 443, 80, 4444, 8443 or 10443, so HTTPS admin access for 192.168.5.67 has to be switched on (or the right port given) before any API login works.

Requirement 10 (firewall stats) is read-only today. Phase 4 adds control on FortiGate and Sophos: block an IP, switch rules on and off, reboot, back up the config. Agreed estimate: **2 weeks**.

Based on the ops session's API research of 2026-10-04. That was desk research only; no firewall was contacted. **"(check)"** marks a point no source confirms. It is checked read-only on the real box, or in the lab, before Orbit relies on it.

## 1. Summary
| Item | Proposal |
|---|---|
| **Scope** | Block or unblock an IP, a small range or a site, with a reason and an expiry. Switch firewall rules on and off. Reboot. Nightly config backups with history and a diff. The firewalls' interfaces, routes and HA state in Orbit (this fills the network list from Phase 1). **Added 6 Oct:** the firewall panel also lists the public IPs, port-forwards and the ports each rule opens (§3.6); "Publish a server" creates Orbit's own port-forward, first of all "Let PCs on other networks reach Orbit" (§3.7). |
| **How** | The Orbit backend calls each firewall's own API, over the pinned HTTPS that "Test connection" already uses. FortiGate: FortiOS REST API with tokens. Sophos: XML API (`/webconsole/APIController`) with an API admin. Orbit creates and edits only its own `orbit-*` objects: one address group and two deny rules at the top. A block adds one member to that group. |
| **Safety** | Separate least-privilege logins per firewall. A never-block list in code. Every change runs: preview → "Confirm it's you" → one change at a time per firewall → snapshot → check after → one-click undo. No reboot and no changes to other rules in market hours (09:00 until the MCX close). Read-only first, then test blocks on test addresses at night. |
| **Backups** | A nightly job in the Orbit backend (not n8n). FortiGate through its API. Sophos to a small FTP drop box in the Orbit VM (recommended). Files are encrypted and kept as 30 nightly + 12 monthly copies, with a diff and an alert when the config changed outside Orbit. |
| **Estimate** | About **10 working days (≈ 2 weeks)**. Options add +0.5–2 days each (§7). |
| **Needs from the user** | The firewall logins (an open question since Phase 1). How many FortiGates and Sophos boxes. The Sophos model and SFOS version. One admin step on this PC if there is a Sophos. The answers in §8. |

## 2. Accounts and access
### 2.1 One login per job, per firewall
| Login | FortiGate (REST API admin, `config system api-user`) | Sophos (Administrator user + device access profile) | Used by |
|---|---|---|---|
| **Read** | `orbit-ro` (exists from guide 04): profile with every group set to read | `orbit-ro` (exists): profile with every area read-only | Dashboard, network list, every preview and check |
| **Control** | `orbit-ctl`, profile `orbit-control`: <ul><li>`fwgrp` custom: address RW, policy RW, service / schedule / others read</li><li>`netgrp`, `loggrp`, `sysgrp` read</li><li>every other group `none`</li></ul> | `orbit-ctl`: Objects RW, Firewall RW, Network read-only, System > Backup RW, everything else None | Block / unblock, rules on/off, Sophos "Backup now" |
| **Backup** | `orbit-backup`: profile `super_admin`, because a global backup needs it ([Fortinet](https://community.fortinet.com/fortigate-3/technical-tip-minimum-permissions-for-fortigate-operations-209328)) | none: Sophos backups go through the control login | The nightly backup job only |
| **Reboot** (optional) | `orbit-pwr`: `sysgrp` cfg RW, everything else read. It is kept apart because "System > Configuration RW" covers most system settings | none: the API has no reboot | The reboot button only |

- Guide 04 step 4 suggests a single `orbit-rw` with `fwgrp` and `sysgrp` read-write. Phase 4 replaces it with the table above, so each token has less power.
- With no reboot login saved, the FortiGate reboot button shows the same guided steps as Sophos.
- **Allowed source: 192.168.5.67/32 only**, the FortiOS `trusthost` and the Sophos "Allowed IP address".
  - Every call leaves the VM's NAT from this address.
  - FortiOS below 7.4.1: a system admin's trusthost must also include it. The workaround is a dummy admin with no rights ([Fortinet](https://community.fortinet.com/fortigate-3/technical-tip-system-admin-s-trusthost-setting-takes-precedence-over-system-api-user-s-trusthost-98727)).
  - Sophos: Backup & firmware > API (v19–v21), or Administration > API access (v22, where the API is off by default). HTTPS admin access must also be on for the LAN zone.
- **The allowlist alone doesn't separate Orbit** from the RDP users of this PC, because they share the same IP. The real protection is the token or password, kept only inside the VM and encrypted. After the move to the Xeon, Orbit gets its own IP and the allowlist narrows to it.
- **FortiOS:**
  - Bearer header only, never `?access_token=`. The URL form is off by default from 7.4.5, and tokens in URLs leak into logs ([FG-IR-24-268](https://www.fortiguard.com/psirt/FG-IR-24-268)).
  - No session login (`/logincheck` changed in 7.6.3).
  - Turn on `rest-api-set` logging, so the firewall keeps its own record of Orbit's changes, only on 7.4.4+ / 7.2.8+.
- **Sophos v19–v21:** the username and password go inside every XML request (there are no tokens).
- **Sophos v22:**
  - It adds API keys (Bearer). A key has the same rights as the admin who made it.
  - The new REST API covers rules, objects, interfaces and routes, but not backup or reboot ([Sophos](https://docs.sophos.com/nsg/sophos-firewall/rest-api/)).
  - If a box runs v22, Orbit uses a key for those and the XML login only for "Backup now" (+0.5 day, decided at step 0).
- **Lockout:** a wrong saved password can trigger the firewall's login lockout for 192.168.5.67, which is also the address of this RDP host. So Orbit stops using a login after its **first** failed sign-in and raises an event. It waits until a super admin saves and tests the login again.

### 2.2 TLS and certificate pinning
Phase 1 already built this (`backend/app/firewalls/base.py`):
- With a saved SHA-256 pin, Orbit checks the certificate in a bare TLS handshake before any request that carries a secret, and again on every answer.
- Without a pin, it uses normal certificate verification.

Phase 4 keeps that and adds:
- The control, backup and reboot logins need a pin, or a certificate from a CA that Orbit trusts.
- Changing the pin, the management IP or any login needs a super admin + step-up. Today it needs only `devices.manage`.
- A changed certificate (after a firmware upgrade or a renewal) stops every write. The message shows the fingerprint seen; a super admin compares it with the firewall and pins it again.

### 2.3 Where the secrets live
- **Today:**
  - One Fernet-encrypted value per firewall in `firewalls.api_token_secret`: token or password, username, port and pin (`backend/app/firewalls/credentials.py`). The SNMP settings are in `snmp_secret`.
  - The API never returns them; the audit log records only whether they are set.
  - A changed management IP drops them.
- **The key:**
  - The key is `ORBIT_ENCRYPTION_KEY`, or a key derived from `ORBIT_SECRET_KEY` when it isn't set.
  - **On the live VM the key is derived**, because `infra/docker-compose.yml` passes only `ORBIT_SECRET_KEY` to the backend.
  - Before control tokens are saved:
    - Set a dedicated `ORBIT_ENCRYPTION_KEY` in `/opt/orbit/.env`.
    - Run a one-time re-encrypt command for what is already saved.
    - Then a leaked session key no longer opens the firewall logins too.
- **Phase 4: one encrypted value per login** (read / control / backup / reboot).
  - Code that only reads never decrypts the control token.
  - Only the nightly backup job decrypts the backup token. No web request ever touches it.
- **Never logged:**
  - No request or header logging of firewall calls.
  - Sophos request bodies carry the password, so they are never stored. Snapshots keep only the answers, with password fields masked.
- **The VM's nightly backup** holds both the database and `.env` (the key), and is pulled to `C:\Orbit-Backups` on this PC. Only admins and the pull account may read that folder; check its permissions once.

### 2.4 Rotation
- **When:**
  - Every 90 days (a reminder on the firewall's Setup tab).
  - At once when someone with firewall admin access leaves.
- **How:**
  - FortiGate: an admin runs `execute api-user generate-key <name>` and pastes the new key. The old key stops working (exactly when: check). FortiOS keys never expire on their own.
  - Sophos: change the API admin's password on the firewall and paste it.
- **In Orbit:**
  - Orbit tests a pasted login read-only before saving it, and keeps the old one if the test fails.
  - Orbit can't rotate its own tokens. That would need admin-management rights, which it doesn't get.

## 3. The actions
For each action: the call, the permission, the risk, the preview checks, the check after and the undo.
- **FortiGate:** FortiOS 7.x REST API. `/api/v2/cmdb/...` holds the config; `/api/v2/monitor/...` gives state and actions.
- **Sophos:** XML API, `POST https://<fw>:4444/webconsole/APIController` with the form field `reqxml` ([Sophos](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/apiContentPage.html)).
- Orbit sends the XML itself with httpx, as in Phase 1, to keep the pinning and the timeouts. The official SDK is only a reference for the tag order.
- **FortiOS 7.4.1+:** each change goes inside a transaction: stage the calls, list them (`transaction-show`), then commit. Any failure aborts the whole change ([Fortinet](https://docs.fortinet.com/document/fortigate/7.4.0/new-features/174532/view-batch-transaction-commands-through-the-rest-api-7-4-1)).

### 3.1 Prepare a firewall for Orbit (once, at night)
| | FortiGate | Sophos |
|---|---|---|
| **Creates** | <ul><li>Address group `orbit-blocked`. Empty is fine from 7.2 ([Fortinet](https://docs.fortinet.com/document/fortigate/7.2.0/new-features/128474)); on 7.0 it needs one placeholder member (check).</li><li>Policy `orbit-block-src`: `orbit-blocked` → all, any interface, deny, log all, `match-vip enable`.</li><li>Policy `orbit-block-dst`: all → `orbit-blocked`.</li><li>Both moved above the first policy: `PUT …/firewall/policy/<id>?action=move&before=<first id>`.</li></ul> | <ul><li>Host `orbit-placeholder` = 192.0.2.1 (a TEST-NET address that is never used).</li><li>Host group `orbit-blocked` with the placeholder.</li><li>FQDN host group `orbit-blocked-sites` with a placeholder (check).</li><li>Drop rules `orbit-block-src` and `orbit-block-dst` with `Position=Top` and logging on.</li></ul> |
| **Why a placeholder (Sophos)** | — | An empty network list in a Sophos rule means **Any**, so a Drop rule with no members would drop everything. The placeholder keeps the group from ever being empty. Orbit never edits these rules' network lists after this step. |
| **Permission** | Control login | Control login |
| **Risk** | <ul><li>Two any → any deny rules at the top. They are safe only while the group holds nothing but what Orbit put there.</li><li>If they are not at the top, an earlier allow rule wins and every block silently does nothing.</li></ul> | The same, plus the empty-list rule above |
| **Preview** | <ul><li>NGFW mode in `cmdb/system/settings`. Profile-based mode only; policy-based mode stays read-only with "not supported yet".</li><li>VDOMs: root only.</li><li>FortiManager management (`cmdb/system/central-management`).</li><li>HA in sync.</li><li>No `orbit-*` names already in use.</li><li>On 7.4.1+: the staged commands are shown and then aborted. Nothing changes.</li></ul> | <ul><li>Sophos Central group membership (a question for the user, plus the revert watch in §4).</li><li>No `orbit-*` names already in use.</li><li>The rule order can be read.</li></ul> |
| **Check after** | <ul><li>Both rules are first, on, deny, and use exactly `orbit-blocked`.</li><li>A policy lookup for a normal PC still hits its usual allow rule.</li></ul> | Get both rules: Status Enable, Action Drop, networks exactly the Orbit group, at the top. Check the order once in the GUI. |
| **Undo** | "Remove Orbit from this firewall": unblock all, delete the two rules, then the group | The same, in reverse order |

### 3.2 Block or unblock an IP, a range or a site
| | FortiGate | Sophos |
|---|---|---|
| **Block** | <ol><li>`POST /api/v2/cmdb/firewall/address` with `orbit-blk-203.0.113.7`, a /32 ipmask and the comment "Orbit #<change> by <user>: <reason>".</li><li>`POST …/firewall/addrgrp/orbit-blocked/member`.</li></ol> A site becomes an address of type `fqdn` in the same group. | One call: `<Set operation="add"><IPHost>` with `<HostGroupList><HostGroup>orbit-blocked</HostGroup></HostGroupList>` ([Sophos](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/system/host%20and%20services/iphost/operations/AddIPHost&EditIPHost.html)). A site becomes an `FQDNHost` in `orbit-blocked-sites` (check). |
| **Unblock** | <ol><li>`DELETE …/addrgrp/orbit-blocked/member/<name>`</li><li>`DELETE …/firewall/address/<name>`</li></ol> | <ol><li>Read the group and write it back without the host. `Set operation="update"` probably replaces the whole list (check).</li><li>`<Remove><IPHost>`.</li></ol> |
| **Permission** | Control login | Control login |
| **Risk** | <ul><li>A wrong IP loses all traffic through the firewall. If it is a trader PC, an RDP server or a trading gateway, trading stops.</li><li>Each change re-checks every open session (FortiOS default `firewall-session-dirty check-all`, [Fortinet](https://docs.fortinet.com/document/fortigate/6.4.0/best-practices/821523/policy-configuration)). That is a CPU spike on a busy 40F.</li></ul> | <ul><li>A wrong IP: the same as FortiGate.</li><li>Two edits of the group at the same moment can lose one (read-change-write). The per-firewall lock prevents that.</li></ul> |
| **Preview** | <ul><li>The never-block lists (§4).</li><li>A single host, or at most a /24.</li><li>Not a firewall interface IP (`cmdb/system/interface`) and not a route's next hop (`monitor/router/ipv4`).</li><li>Not already in the group, and the name is free (404).</li><li>Both Orbit rules are still first and intact.</li><li>**Policy lookup** shows the rule that matches now: `GET /api/v2/monitor/firewall/policy-lookup?srcintf=<port>&sourceip=<ip>&protocol=6&dest=8.8.8.8&destport=443`. `srcintf` is the interface whose network holds the IP (WAN for outside addresses).</li><li>Who uses the IP: the Orbit device, the user signed in, last seen, data today.</li><li>The config revision (`monitor/system/config-revision`).</li></ul> | <ul><li>The never-block lists, checked against the `Interface`, `Alias` and `VLAN` IPs and the `UnicastRoute` gateways.</li><li>The group exists; show its current members.</li><li>No host with this IP under another name (`Get IPHost`).</li><li>The Orbit rules are intact.</li><li>Who uses the IP.</li></ul> |
| **Check after** | The policy lookup now hits `orbit-block-src`, and the group has the member | Get the group: the host is in it, and the rules are intact |
| **Undo** | Unblock (one click) | Unblock (one click) |

- **What a block does:**
  - It stops traffic that passes this firewall: internet, other networks, branch VPN.
  - Traffic inside one LAN (PC to PC behind the same switch) never passes the firewall.
  - To cut a PC off completely: a Phase 2 script that disables its network card, or the switch port.
- **Traffic to the firewall itself** (admin page, VPN login) needs a FortiOS local-in policy or a Sophos "local service ACL exception". It is not in v1 (option, §7).
- **Names can't contain "/"** (it is part of the URL), so a range becomes `orbit-blk-10.1.2.0_24`.
- **Expiry:**
  - Every block has one: 1 hour / 24 hours / 7 days / until removed. Orbit's own job removes it.
  - Internal IPs default to 24 hours, because DHCP may give the address to another PC later.
  - Orbit also warns when a blocked internal IP turns up on a different device.
- **Bulk** (e.g. 20 attacker IPs from the syslog):
  - FortiGate: one transaction, so the sessions are re-checked once.
  - Sophos: one group update.
- **The FortiOS temporary ban list** (`monitor/user/banned/add_users` with an expiry) is not in v1. Its permission, its scope and whether it survives a reboot are unknown (option, §7).

### 3.3 Switch a rule on or off
| | FortiGate | Sophos |
|---|---|---|
| **Call** | <ul><li>Read: `GET …/firewall/policy/<policyid>`</li><li>Change: `PUT …/firewall/policy/<policyid>` with `{"status":"disable"}` or `{"status":"enable"}`</li></ul> | <ul><li>Read the whole rule (`<Get><FirewallRule>` by name).</li><li>Write it back with only `<Status>` changed (`Set operation="update"`).</li><li>Not the SDK's `update_rule`: it re-sends a fixed template and could reset fields outside it (check).</li></ul> |
| **Permission** | Control login (policy RW) | Control login (Firewall RW) |
| **Risk** | <ul><li>Turning off an allow rule cuts that traffic at once: trading, branch RDP, internet.</li><li>Turning on an old allow rule, or off a deny rule, reopens access that was closed on purpose.</li><li>Rule names can repeat or be empty.</li></ul> | <ul><li>The same as FortiGate.</li><li>A rewrite of the rule could also change other fields.</li></ul> |
| **Preview** | <ul><li>The rule is identified by policyid + uuid + name, and must match what the user saw on screen.</li><li>Show its source, destination, service and action.</li><li>Hit count and last use (`monitor/firewall/policy`).</li><li>HA in sync (`monitor/system/ha-checksums`).</li><li>The window rule (§4).</li><li>A snapshot of the rule.</li></ul> | <ul><li>The full rule XML is saved.</li><li>The window rule (§4).</li></ul> |
| **Check after** | Read it again: only `status` changed, and the HA checksums match again | <ul><li>Read it again and diff: only `Status` may differ.</li><li>If anything else changed, Orbit writes the saved copy back and raises an event.</li><li>Proven on a test rule before any real rule.</li></ul> |
| **Undo** | Switch it back (one click). Refused if the rule changed in the meantime (uuid or other fields). | The same |

**Who may switch what:**
- **Orbit's own two rules:** "Pause all blocks" and "Resume" (super admin, step-up).
- **Rules a super admin marked "staff may switch"** (e.g. a guest Wi-Fi rule or a "YouTube allowed" rule): staff with `firewall.rules`.
- **Any other rule:** super admins only, with a reason, only in the change window.

### 3.4 Reboot
| | FortiGate | Sophos |
|---|---|---|
| **Call** | `POST /api/v2/monitor/system/os/reboot` with `{"event_log_message":"Orbit: reboot by <user>, change #<id>"}` ([Fortinet's Ansible docs](https://ansible-galaxy-fortios-docs.readthedocs.io/en/main/fortios_monitor.html)) | **No API call.** Neither the XML API (v19–v21) nor the v22 REST API has one. Orbit shows a guided click list instead: the firewall's admin page → admin menu (top right) → Reboot device (check the path on the box), with the same checks. The admin ticks "Done" and Orbit watches the box come back. |
| **Permission** | Reboot login (`orbit-pwr`). Without one: the guided steps, as on Sophos. | The person needs System > Reboot/Shutdown on the firewall |
| **Risk** | <ul><li>Standalone 40F: every line through it stops for several minutes (internet, branch VPN and RDP, any trading traffic routed through it).</li><li>HA: a failover; if the peer is out of sync, the wrong config becomes active.</li><li>Unsaved config is lost if `cfg-save` isn't automatic.</li><li>If it doesn't come back at night, nobody is there to power-cycle it.</li></ul> | The same |
| **Preview** | <ul><li>Change window only (§4).</li><li>`monitor/system/status`.</li><li>HA peer present and in sync.</li><li>`cfg-save` = automatic (the field to read: check).</li><li>A good backup from the last 60 minutes (the backup job takes one on request).</li><li>No other admin logged in (`monitor/system/current-admins`).</li><li>Super admin + step-up + a reason + typing the firewall's name.</li></ul> | <ul><li>Change window only.</li><li>SNMP: HA state and uptime.</li><li>Age of the last backup.</li></ul> |
| **Check after** | <ul><li>Poll `system/status` every 15 s for up to 10 minutes.</li><li>Then compare the config revision and the backup hash.</li></ul> | <ul><li>SNMP uptime starts again.</li><li>The firewall stats come back.</li></ul> |
| **Undo** | None, which is why it comes last in the rollout | None |

### 3.5 Configuration backup
| | FortiGate | Sophos |
|---|---|---|
| **Call** | `POST /api/v2/monitor/system/config/backup?scope=global` on 7.4/7.6, where GET returns 405 ([Fortinet](https://community.fortinet.com/fortigate-3/troubleshooting-tip-resolving-405-method-not-allowed-error-when-generating-system-backup-via-api-on-fortigate-7-6-0-217301)). GET on 7.0/7.2. | `<BackupRestore_Now><ScheduleBackup>` ([Sophos](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/system/backup%20%26%20firmware/backuprestore/operations/ScheduleBackup&ScheduleBackupNow.html)), inside `<Set operation="update">` (check), with: <ul><li>`BackupMode` FTP</li><li>`FTPServer` 192.168.5.67 (an IP only)</li><li>`Username` and `Password`</li><li>`FtpPath` (may not contain "/")</li><li>`EncryptionPassword` (12+ characters)</li></ul> The only modes are FTP, Mail and Local. |
| **Permission** | Backup login (`super_admin`) | Control login (System > Backup RW) |
| **Risk** | <ul><li>Almost none for traffic (a short CPU load).</li><li>The file holds secrets: password hashes, VPN keys.</li></ul> | <ul><li>The same.</li><li>FTP sends its own login in clear text on the LAN.</li><li>It must not overwrite the admin's own backup schedule.</li></ul> |
| **Checks** | <ul><li>The answer is not empty and starts with `#config-version=` (check).</li><li>Its size is close to the last one.</li><li>Its SHA-256 is kept.</li></ul> | <ul><li>`Get BackupRestore` before and after: the admin's schedule is unchanged. If "Backup now" changed it, Orbit writes it back (check).</li><li>The file arrived and its size is plausible.</li></ul> |
| **Diff** | A text diff, with secret lines masked | The file is an encrypted archive. Orbit diffs its own "logical snapshot" instead: Get of IPHost, IPHostGroup, FirewallRule, Interface, VLAN, Alias, Zone and UnicastRoute. |
| **Undo / restore** | Restore stays manual on the firewall; Orbit gives the file | The same. Orbit shows the encryption password with the download, because a restore needs it. |

**Sophos transport: choose one.**
| Option | What it needs | For | Against |
|---|---|---|---|
| **FTP drop box in the Orbit VM (recommended)** | <ul><li>A tiny FTP container: write-only, one user per Sophos, no listing, no download.</li><li>Host port-forwards TCP 21 and 30000–30003 (passive) to the VM. The FTP server announces 192.168.5.67.</li><li>**The drop box opens only during the nightly job** (about 5 minutes); the backend switches the FTP user on and off.</li><li>**One admin step on this PC:** a Windows Firewall inbound rule for those ports, allowed only from the Sophos IPs, all profiles. About 5 minutes, no reboot, no driver; it fits the next admin visit.<ul><li>The live QA on 4 Oct found Windows Firewall **off** on this host. So the drop box works without the rule today.</li><li>The rule is added anyway, so nothing breaks, and the Sophos-only limit applies, if someone turns the firewall back on.</li></ul></li><li>For a branch Sophos: an allow rule on the head-office firewall.</li></ul> | <ul><li>Stays on the LAN, with no third party and no internet.</li><li>Works the same for every Sophos.</li><li>Leaves the firewall's mail settings alone.</li></ul> | <ul><li>One more admin step.</li><li>FTP is clear text. But the backup itself is encrypted by Sophos, and the FTP login only opens a write-only drop box that is open for a few minutes a night.</li><li>While Windows Firewall stays off, the source limit is not enforced: any LAN PC could reach port 21 during those minutes. Behind the VM's NAT the FTP server can't see the real source either.</li></ul> |
| Mailbox | <ul><li>The firewall's mail settings (an SMTP relay)</li><li>A mailbox, plus its IMAP password in Orbit</li><li>Internet from the VM</li></ul> | No admin step on this PC | <ul><li>Firewall configs sit in a mailbox at a mail provider.</li><li>Depends on the firewall's mail setup, which also sends its alerts.</li><li>Attachment size limits.</li></ul> |
| Local only | Nothing | — | The file stays on the box, so it is lost with the box |
| Sophos Central (an extra copy, free) | The box is registered in Central | Central keeps the last 5 backups, downloadable by hand ([Sophos](https://docs.sophos.com/central/customer/help/en-us/ManageYourProducts/GlobalSettings/ProductsServices/FirewallBackup/)) | Not automated for Orbit. Central's export API needs SFOS 22 MR2 and a paid subscription ([avanet](https://www.avanet.com/en/kb/sophos-firewall-central-api-configuration-import-export/)). |

**Checked on this PC** (2026-10-04, a local read-only check):
- Nothing listens on TCP 21 or 30000–30010, and no IIS FTP or SMTP service is installed. Host port 21 is free.
- The Sophos backup form has no port field (only IP, user, password and path), so the drop box must use port 21.
- Whether SFOS uses passive or active FTP is checked in the first real backup. Passive needs the forwarded range.
- The NAT rules can be added to the running VM with `VBoxManage controlvm … natpf1` (check), or at the next planned VM restart after hours.

### 3.6 Interfaces, routes, HA, CPU and memory (read login)
| Data | FortiGate | Sophos |
|---|---|---|
| Interfaces | `cmdb/system/interface` (IP, VLAN, role, alias) + `monitor/system/interface` (link, speed) | `<Get><Interface/>`, `<VLAN/>`, `<Alias/>`, `<Zone/>` |
| Routes | `monitor/router/ipv4` (connected + static + dynamic) + `cmdb/router/static` | `<Get><UnicastRoute/>` |
| HA | `cmdb/system/ha`, `monitor/system/ha-peer`, `monitor/system/ha-checksums` | SNMP, SFOS MIB: HA status, current and peer state ([MIB](https://mibs.observium.org/mib/SFOS-FIREWALL-MIB/)) |
| CPU / memory / sessions / uptime | SNMP (Phase 1, unchanged); `monitor/system/resource/usage` as the fallback | SNMP (Phase 1) |
| Config revision, admins logged in | `monitor/system/config-revision`, `monitor/system/current-admins` | — |
| **Public IPs and port-forwards** (added 6 Oct) | `cmdb/firewall/vip` (external IP and port → internal IP and port) + the WAN interfaces' IPs from `cmdb/system/interface` | `<Get><NATRule/>` (DNAT rules) + the WAN port IPs (check) |
| **Rules and the ports they open** (added 6 Oct) | `cmdb/firewall/policy` (from → to, addresses, services, action, on/off) + `cmdb/firewall.service/custom` (the ports behind each service name) + `monitor/firewall/policy` (hits) | `<Get><FirewallRule/>` + `<Services/>` (check) |
| **The firewall's own admin access** (added 6 Oct) | `allowaccess` per interface, `admin-sport` / `admin-port`, trusted hosts | Device access per zone, admin port (check) |

The FortiOS endpoints, including `policy-lookup`, `network/arp` and `system/dhcp`, are listed in [Fortinet's Ansible docs](https://ansible-galaxy-fortios-docs.readthedocs.io/en/galaxy-2.1.6/fortios_monitor_fact.html).

**What Orbit does with this data** (read login, every 15 minutes):
- **Networks page:**
  - Each interface subnet becomes a network with `source: firewall`, with the interface IP as gateway, the VLAN, the firewall and the firewall's branch. (This source exists today, but only demo data fills it.)
  - An existing agent or manual network with the same range only gets linked (firewall and gateway). It is never renamed or given a new purpose.
  - Routed subnets are listed with their next hop: branch LANs over VPN, and whatever sits behind the trading gateways.
  - A next hop that is a trading line's gateway suggests the purpose "trading".
  - This shows the real path that the project brief still marks as "believed".
- **Firewall card:** HA state and "in sync", config revision, admins logged in.
- **Never-block list:** the interface IPs and next hops come from here.
- **Polling:** state at most every 60 s, config tables every 15 minutes, one request at a time per firewall (the 40F is a small box).
- **Firewall panel, "Addresses and ports" (added 6 Oct):** one screen per firewall that answers "which IPs and which ports are there": every interface with its IP and subnet, the public (WAN) IPs, every port-forward (public IP:port → which device, linked to its Orbit device page), and every rule that lets traffic in with its ports. Read login only; it changes nothing. It is the first thing built after the user has added the firewalls, so the real setup can be checked before any control.

### 3.7 Publish a server (port-forward) and PCs on other networks (added 6 Oct)
**The problem.** A PC on another router or internet line can't reach 192.168.5.67, a private address behind the office FortiGate (lab check on 6 Oct: a PC on 192.168.0.247 behind 192.168.0.1 → 192.168.2.1 → its ISP, public IP 103.163.63.199; Orbit Setup timed out on both Orbit addresses). Orbit lists every network by itself; only the route is missing. Outgoing traffic is allowed on every normal router, so nothing changes on the other routers.

**The fix, once per office firewall (not per PC):**
1. A port-forward on the office firewall: one office **static** public IP (the Orbit host goes out on 115.241.72.138; to be confirmed as static), TCP 8443 → 192.168.5.67:8443 and TCP 10051 → 192.168.5.67:10051, and a WAN → LAN rule for only these two services to this one server. Done by the firewall admin by hand, or later by Orbit's "Publish" button.
2. **Orbit Setup and the agent find it by themselves:** Setup tries 192.168.5.67, 192.168.72.67, then the public address (built into the EXE when it is made); the installer writes whichever answered into the PC's hosts file (`orbit`). Nobody types an address. Setup already sends the TLS name `orbit` to any address, so the Orbit certificate works through the forward.
3. **Before the forward opens:**
   - the public path serves only what PCs need (Orbit Setup's routes, agent updates and policies, the MeshCentral agent connection, Zabbix); the dashboard login and API stay office-only. The VM's NAT shows every client as the same address, so this needs its own listener: the forward points at a second host port that reaches an agent-only site in Caddy;
   - Zabbix `psk-only` (all PC data encrypted), after this PC and the trader PC are reinstalled;
   - install codes stay on (the ON/OFF switch at ON) and Pending approval stays the gate;
   - Orbit's Windows Firewall rules on the host allow only private sources today (the firewall itself is off): the public sources need adding, an admin step.
4. Per network afterwards: Orbit Setup on one PC by hand, the rest with "Install by IP" from the dashboard (built, not live yet).

**"Publish a server" (control login, super admins only):**
- Orbit creates only its own `orbit-pub-*` objects: one VIP / DNAT rule per published service and one allow rule, with a fixed list of what may be published (first: Orbit itself, 8443 + 10051 → 192.168.5.67). Never an admin port of the firewall, never RDP (3389) to the internet, never "any port".
- The same pipeline as every write (§4.3): preview (which public IP and port, what it reaches, whether that public port is already used by another forward), "Confirm it's you", snapshot, check after (a test connection from Orbit), audit, one-click undo. In the change window unless it only adds Orbit's own objects.
- Optional source limit: the public IPs of known branch lines (from the Lines page); open to all only when the user chooses it.
- Sophos: a DNAT rule + a firewall rule (the "server access" pattern) through the XML API (check).

**If the office firewall can't be changed:** a relay on a small cloud server: Orbit keeps a tunnel out to it and outside PCs connect to its public IP (the same built-in second address in Setup). Free tiers exist but need a sign-up with a card; 1–2 days of work; one more machine to watch. Only if the user chooses it.

## 4. Safety rules
1. **Orbit's own objects only.** Orbit creates, edits and deletes only `orbit-*` objects, and moves only its own two rules (to the top). For any other rule it only switches it on or off. It never edits another field of such a rule, never deletes it and never reorders it.
2. **Never-block lists.** They are enforced in code. Super admins can add entries, but not remove the built-in ones.

   | List | Contents | Who can override |
   |---|---|---|
   | **Never** | <ul><li>Every firewall interface IP, VIP and management IP.</li><li>192.168.5.1 and every gateway / next hop in the firewalls' routes.</li><li>The 5 trading gateways: 192.168.22.1, 192.168.28.1, 192.168.10.1, 192.168.71.1, 192.168.75.1.</li><li>The Orbit host: 192.168.5.67 and 192.168.72.67.</li><li>DNS 8.8.8.8 and 4.2.2.2 (and any DNS the firewalls use).</li><li>The office's 15 static public IPs and the ISPs' gateways.</li><li>0.0.0.0/8, broadcast, multicast, loopback and link-local addresses.</li><li>Anything wider than /24.</li></ul> | Nobody |
   | **Protected** | <ul><li>RDP servers, shared PCs and Trading PCs.</li><li>Every device on a trading network.</li><li>Admin PCs (a list in Settings).</li><li>The brokers' and exchanges' server IPs, once known.</li><li>Any range (/31 to /24).</li></ul> | A super admin, with step-up and a reason. Not in market hours. |
   | Normal | Other internal IPs (24-hour expiry by default), outside IPs and sites | `firewall.block` + step-up |
3. **One pipeline for every write:**
   1. The preview checks (§3).
   2. A confirmation dialog that shows exactly what changes: the IP and who uses it, the rule, its hit counts, the firewall.
   3. "Confirm it's you": the password, or the 2FA code for a super admin who has 2FA on. Recommended: both super admins turn 2FA on before control goes live.
   4. The per-firewall lock.
   5. A snapshot of the touched objects plus the config revision.
   6. The change.
   7. The check after.
   8. An audit row: before and after, the user, the reason, the revision.
   9. Undo is ready.
4. **One change at a time per firewall** (a lock in the database). On a FortiGate, at least 30 s between policy changes, because each change re-checks every session.
5. **Change window.**
   - Reboots and switching rules that Orbit doesn't own happen only in the window.
   - Default: weeknights **00:15–08:00** and weekends, editable. It avoids the hour before the open and the whole MCX evening session.
     - The MCX close moves with US daylight saving: 23:30 from March to early November, **23:55 from November to March** ([ICICI](https://www.icicidirect.com/ilearn/currency-commodity/articles/mcx-revision-in-trading-hours-from-march-09-2026)).
     - So a fixed 23:45 start would fall inside trading in winter.
   - Blocks of normal addresses work at any time; stopping an attack fast is their point.
   - A **Freeze** switch (super admins) stops every firewall write, e.g. for Muhurat trading or an audit. Exchange holidays and special sessions aren't in Orbit's calendar.
6. **Fail closed.** Orbit makes no write and raises an event if it finds any of these:
   - a pin mismatch
   - a missing or changed Orbit rule
   - an Orbit rule no longer at the top
   - a Sophos rule whose network list isn't exactly the Orbit group
   - an unexpected answer
7. **Logins:** stop after the first failed sign-in (lockout risk for 192.168.5.67), raise an event, and wait for a super admin to save and test it again.
8. **Reconcile every 15 minutes** (read login).
   - Compare Orbit's blocks with the firewall's group, and check that Orbit's rules are intact and at the top.
   - A difference raises an event: "Changed on the firewall outside Orbit (another admin, FortiManager or Sophos Central?)".
   - Orbit never re-applies anything by itself.
9. **Central management.**
   - FortiOS `system/central-management` is read at setup. For Sophos Central: a question for the user plus the reconcile above.
   - A box whose config is pushed by FortiManager or Central stays read-only in Orbit unless the user decides otherwise.
10. **Rollout order:**
    1. Read-only for a week: network list, backups, reconcile.
    2. Prepare one firewall and test blocks on TEST-NET addresses (192.0.2.x) after the MCX close; then one real outside IP.
    3. Switch a test rule on and off.
    4. Reboot last, in a maintenance window, with someone who can power-cycle the box that night.

    Live steps are the user's, or the ops session's with the user's OK, from a click list in the demo guide.
11. **Sophos SG / UTM 9** (end of life since 2026-06-30, [avanet](https://www.avanet.com/en/blog/sophos-utm-end-of-life-2026/)): read-only over SNMP with the generic template. Orbit shows "Replace this firewall"; no control.
12. **Firewall control never depends on n8n.**

## 5. Dashboard
**Firewalls page:** each firewall gets its own page. The list cards keep today's stats and add "12 blocked by Orbit · backup 00:31 ✓ · HA in sync".

| Tab | What | Who |
|---|---|---|
| Overview | Today's stats, plus HA state, config revision, number blocked by Orbit, last backup, admins logged in | `firewalls.view` |
| Blocked | <ul><li>A list of IPs and sites: who uses each (device link), reason, by whom, since, expiry, hits.</li><li>Buttons: Block…, Unblock, Extend, Pause all blocks.</li></ul> | <ul><li>See: `firewalls.view`</li><li>Change: `firewall.block` (protected addresses: super admin)</li></ul> |
| Rules | <ul><li>Every rule in order: id, name, from → to, service, action, on/off, hits, last used.</li><li>Badges "Orbit" and "staff may switch".</li><li>On/off switches.</li></ul> | <ul><li>See: `firewalls.view`</li><li>Switch: §3.3</li></ul> |
| Backups | <ul><li>Date, size, SHA-256, "changed" (+/− lines), "changed outside Orbit".</li><li>Buttons: Diff, Backup now, Keep forever, Download.</li></ul> | <ul><li>List and diff: `firewall.backup`</li><li>Download: super admin + step-up</li></ul> |
| Networks | The interfaces and routes found, and the Orbit networks they link to | `firewalls.view` |
| **Addresses and ports** (added 6 Oct) | <ul><li>Interfaces with IP and subnet, the public IPs.</li><li>Port-forwards: public IP:port → device (link to its page).</li><li>Rules that let traffic in, with their ports.</li><li>Summary first (counts per public IP), details on click.</li></ul> | `firewalls.view` |
| **Published** (added 6 Oct) | <ul><li>Orbit's own port-forwards: what, public IP:port, source limit, since, by whom, last test.</li><li>Buttons: "Let PCs on other networks reach Orbit", Test, Remove.</li></ul> | Super admins |
| Changes | Every Orbit change on this firewall: state, before and after, undo | `firewalls.view` |
| Setup | <ul><li>The logins (read / control / backup / reboot): saved, tested, age, rotation reminder.</li><li>The pin.</li><li>"Prepare this firewall" and "Remove Orbit from this firewall".</li><li>Checks: version, mode, VDOMs, HA, central management.</li></ul> | Super admins |

- **"Test connection", extended:**
  - Each saved login is tested on its own, with read calls only. It never writes.
  - It shows the firmware, NGFW mode, VDOMs, HA, central management and `cfg-save`.
  - It shows whether Orbit's objects exist and its rules are at the top.
  - It shows the certificate fingerprint seen, and a trusted-host hint on FortiOS below 7.4.1.
- **Device page:**
  - "Block on firewall…" in the actions menu.
  - Orbit picks the firewall(s) from the device's networks and says what a block does and doesn't do.
  - A banner while blocked: "Blocked on HO-FGT-01 since 14:05 by admin, ends tomorrow 14:05", with Unblock.
  - Protected devices say why the button needs a super admin, or why it is off.
- **Internet usage page and a PC's Sites card:** "Block site" next to each site (an FQDN block).
- **Overview / Security page:**
  - A "Firewalls" tile: backups OK last night, changes outside Orbit.
  - Issues `firewall_backup_failed` and `firewall_changed_outside_orbit`.
- **Settings → Firewall control** (super admins): change window, Freeze, the never / protected lists (add only), default expiries, backup retention, the Sophos FTP drop box on/off.

**Rights** (Staff page, each with its own switch, as in Phase 2b):
| Right | Allows |
|---|---|
| `firewalls.view` (exists) | See stats, the blocked list, rules, networks and the change history |
| `firewall.block` (new; replaces `firewall.control`, which is in the catalog but not used yet) | Block, unblock and extend normal addresses and sites, on firewalls of branches in the user's manage scope |
| `firewall.rules` (new) | Switch the rules a super admin marked "staff may switch" |
| `firewall.backup` (new) | See backups and diffs; "Backup now" |
| Super admins only | <ul><li>Protected addresses</li><li>Other rules, Pause all blocks</li><li>Reboot</li><li>Downloading configs</li><li>Logins and pins</li><li>Prepare / remove</li><li>The lists, Freeze</li></ul> |

- **Migration:** anyone who holds `firewall.control` gets `firewall.block` + `firewall.rules`, so nobody loses anything. The old key is still accepted for one release, as with `remote.connect`.
- **Scope:** the firewall's branch must be in the user's manage scope. Head-office firewalls need "all branches".
- **Step-up:** every write needs it.

**Audit:**
- Action keys: `firewall.prepare`, `firewall.block`, `firewall.unblock`, `firewall.rule`, `firewall.pause`, `firewall.reboot`, `firewall.backup`, `firewall.backup_download`, `firewall.login`, `firewall.freeze`.
- Refusals are audited too.
- Detail: before and after, the reason, the firewall's revision, the change id. Never secrets.

**Events** (Phase 5 sends them as alerts):
| Event | Severity | Meaning |
|---|---|---|
| `firewall_change_failed` | Warning | An Orbit change didn't go through |
| `firewall_changed_outside_orbit` | Warning | The firewall changed without Orbit |
| `firewall_block_expired` | Info | A block ended by itself |
| `firewall_blocked_ip_moved` | Warning | A blocked internal IP now belongs to another device |
| `firewall_login_failed` | Warning | A login was rejected; Orbit stopped using it |
| `firewall_backup_failed` | Warning; critical after 2 nights | The nightly backup didn't arrive |
| `firewall_rebooted` | Info | The firewall restarted |
| `firewall_cert_changed` | Critical | The certificate changed; writes stopped |

## 6. Nightly config backups
- **Where: the Orbit backend, not n8n.**
  - PHASES.md lists "firewall config backups" under Phase 5 (n8n). But the agreed architecture says n8n handles automations only and Orbit must keep working without it.
  - So the backup job moves to Phase 4, as a backend loop like the power schedules and data retention.
  - In Phase 5, n8n only turns `firewall_backup_failed` and `firewall_changed_outside_orbit` into Telegram / email alerts.
- **When:**
  - Nightly at **00:30 IST**: after the MCX close all year, and before the VM's own nightly backup (01:30), so that backup carries the new files.
  - Also from the "Backup now" button, and before a reboot.
  - One firewall at a time, with one retry after 30 minutes.
- **How:**
  - **FortiGate:** the backup login, which only this job decrypts.
  - **Sophos:** "Backup now" to the FTP drop box. The backend picks the file up, encrypts it and deletes the plain copy at once.
  - **Both brands:** also a logical snapshot (the JSON / XML of objects and rules) for diffs.
- **Storage:**
  - A new backend-only volume `orbit-fw-backups`, like `orbit-releases`. Each file is Fernet-encrypted with `ORBIT_ENCRYPTION_KEY`.
  - A `firewall_backups` table: firewall, time, size, SHA-256, source, changed, outside-Orbit flag, kept forever.
  - A night with an identical config stores no new file.
- **Retention:**
  - 30 nightly + 12 monthly (the first of each month) + anything marked "Keep forever".
  - A 40F config is a few MB at most (check), so it's a few hundred MB at worst for 4 firewalls. Mind E: (the VM's disk), which is tight.
- **Never in git**, and never in agent bundles.
- **Off the VM:** the files are part of the VM's nightly backup, which is pulled to `C:\Orbit-Backups`, a folder only admins may read.
- **Download:** super admins only, with step-up, audited. A Sophos file comes with its encryption password, which a restore needs.
- **Diff:**
  - FortiGate: a text diff with secret lines masked (`ENC …` values, private keys).
  - Sophos: a diff of the logical snapshot.
  - "Changed outside Orbit" means the diff has a change that no Orbit change explains. It raises an event.
- **Restore:** done by hand, on the firewall's own page, with the file. Orbit doesn't restore, because one wrong file takes the office offline.
- **If the user refuses a FortiGate `super_admin` token:**
  - Fallback 1: a VDOM-scope backup with a read-everything profile, plus the logical snapshot. It leaves out the global settings (admins, interfaces, HA).
  - Fallback 2: the FortiGate pushes its own backup to the drop box from an auto-script (`execute backup config ftp|sftp`, check). There is no super_admin token in Orbit, but the drop-box login sits on the firewall.

## 7. Steps and days
Days are working days with parallel helpers, as in Phases 2 and 3. Steps 3–5 can run side by side once step 2 is done.

| # | Step | What | Days |
|---|---|---|---|
| 0 | Answers + a read-only look at the real boxes | <ul><li>The user's answers (§8).</li><li>With the read login: versions, NGFW mode, VDOMs, HA, central management, licences, admin ports, and which interface 192.168.5.67 arrives on.</li><li>Guide 04 updated with the Phase 4 accounts.</li></ul> | 0.5 |
| 1 | Logins and connectors | <ul><li>Per-firewall logins (read / control / backup / reboot), each tested read-only before saving; the rotation reminder.</li><li>FortiOS and SFOS write clients on the existing pinned HTTPS: one request at a time, 15 s timeout (120 s for backups).</li><li>The dedicated `ORBIT_ENCRYPTION_KEY` and the re-encrypt command.</li><li>Fake FortiOS and SFOS servers for the tests.</li></ul> | 1.5 |
| 0b | **Read-only firewall panel** (added 6 Oct; first, right after the user adds the firewalls) | <ul><li>Interfaces, IPs, routes, public IPs, port-forwards and rules with their ports (§3.6) on the firewall's page; interface subnets into Networks.</li><li>Read login only.</li></ul> | 1.5 |
| 0c | **PCs on other networks** (added 6 Oct) | <ul><li>The public address built into Orbit Setup and the installer as the last automatic try (§3.7).</li><li>The agent-only public listener (second host port, Caddy site without the dashboard).</li><li>Guide: the port-forward for the firewall admin; `psk-only` first.</li></ul> | 1.5 |
| 2 | Change pipeline | <ul><li>`firewall_changes` / `firewall_blocks` / `firewall_backups` tables (one migration, the next free number: `0017`–`0021` are taken in the build tree on 6 Oct).</li><li>The per-firewall lock, the never / protected lists, the change window and Freeze, step-up.</li><li>Snapshot, check after, audit, undo.</li><li>Reconcile, events, rights.</li></ul> | 1.5 |
| 3 | Block / unblock | <ul><li>"Prepare this firewall" and "Remove Orbit".</li><li>Block an IP, range or site with a reason and expiry; unblock; the expiry job.</li><li>Bulk blocks as one transaction.</li><li>Buttons on the device page and the Internet usage page.</li></ul> | 2 |
| 4 | Rules, reboot, network list | <ul><li>Rule list with hits; switches per §3.3; "Pause all blocks".</li><li>FortiOS reboot by API; Sophos guided steps.</li><li>Interfaces, routes and HA into Networks and the firewall card.</li></ul> | 1.5 |
| 4b | **Publish a server** (added 6 Oct) | <ul><li>Orbit's own `orbit-pub-*` port-forward + allow rule from a fixed list (first: Orbit, 8443 + 10051); preview, step-up, check after, undo.</li><li>The "Published" tab.</li></ul> | 1 |
| 5 | Config backups | <ul><li>The nightly backend job and the FortiOS backup login.</li><li>The Sophos FTP drop box: container, port-forwards, the admin's firewall-rule script.</li><li>Encrypted store, retention, masked diff, "changed outside Orbit", download.</li></ul> | 1.5 |
| 6 | Tests, lab, live, demo | <ul><li>Full suites; the lab FortiGate-VM.</li><li>Live: read-only first, then Prepare and TEST-NET blocks after the MCX close.</li><li>An operator guide; the Phase 4 demo.</li></ul> | 1.5 |
| | **Total** | | **≈ 10 (≈ 2 weeks), plus ≈ 4 for the 6 Oct additions (0b, 0c, 4b)** |
| opt | Website lists / categories on the firewalls | Phase 3 row 15. An Orbit web filter profile / URL group that the admin attaches once to the internet rules. Categories need FortiGuard web filtering or Sophos Web Protection licences. | +2 |
| opt | Block traffic to the firewall itself | FortiOS local-in policy / Sophos local service ACL exception | +1 |
| opt | FortiOS temporary ban list · firewall ARP + DHCP tables into the network scan · live "config changed by <admin>" from syslog · SFOS v22 REST with keys (only if a box runs v22) | | +0.5 each |

**Dependencies:**
- ~~**Phase 3 is done and demoed first** (one phase at a time).~~ The user moved firewall control up on 6 Oct: it runs alongside Phase 3. Shared files (models, permissions, migrations, the menu) follow the coordination board's claims.
- **The firewall logins** (the open question since Phase 1) and the Phase 1 firewall prep (guide 04: SNMP, syslog, read-only API). A working read login is where Phase 4 starts.
- **How many FortiGates and Sophos boxes:**
  - With only FortiGates, the Sophos drop box and its admin step drop out (about −1 day).
  - The Sophos model and SFOS version decide the API: v19–v21 use the XML API, v22 adds keys, and SG / UTM 9 stays read-only.
- **The admin step on this PC** (only if there is a Sophos).
- **Nights after the MCX close** for the first real changes, and the user's OK for each live step.
- **A small shared fix, flagged to the build session:**
  - `backend/app/market_hours.py` closes MCX at 23:30 all year. From November to March (US standard time) MCX runs until 23:55.
  - So from 2 Nov 2026, the Phase 2 power rule and the Phase 3 window are 25 minutes short.
  - It's not Phase 4 work, but it is needed before Phase 4's window rule.

**Lab (nothing to buy):**
| Option | Realistic? | Notes |
|---|---|---|
| **FortiGate-VM permanent evaluation licence** | **Yes** | <ul><li>**Licence:** free with a FortiCare account (one per account) ([Fortinet](https://docs.fortinet.com/document/fortigate/7.4.2/administration-guide/441460)).</li><li>**Limits:** 1 vCPU, 2 GB RAM, at most 3 interfaces, 3 firewall policies and 3 routes; low encryption except admin access; no FortiGuard.</li><li>**Enough for the tests:** 3 policies = Orbit's 2 deny rules + 1 allow rule. That covers Prepare, block, policy lookup, a rule switch, backup, reboot and transactions.</li><li>**Image:** official images are for KVM, VMware and Hyper-V; VirtualBox needs a check. Use the same FortiOS version as the office 40F.</li><li>**On this PC:**<ul><li>Its disk goes in `C:\Orbit-Lab`, never on E:.</li><li>It starts only with the Windows lab VMs off, so the host keeps 3 GB of RAM free.</li><li>Tests on this PC reach it through a 127.0.0.1 port-forward. The live Orbit is never pointed at it.</li></ul></li></ul> |
| Sophos Firewall VM | **Only as a stretch** | <ul><li>**Home Edition:** free, but licensed for non-commercial home, lab and educational use ([Sophos community](https://community.sophos.com/sophos-xg-firewall/f/recommended-reads/137737/sophos-firewall-home)). A firm's lab is a grey area.</li><li>**Business trial:** 30 days.</li><li>**Hypervisors:** VMware, KVM, Hyper-V and Citrix; not VirtualBox ([Sophos](https://docs.sophos.com/nsg/sophos-firewall/21.0/help/en-us/webhelp/onlinehelp/VirtualAndSoftwareAppliancesHelp/)).</li><li>**RAM:** about 4 GB (check).</li><li>**Plan instead:**<ul><li>A fake SFOS server in the tests.</li><li>Read-only checks on the real box.</li><li>The first real writes on a TEST-NET address at night, with an immediate undo.</li></ul></li><li>Try the 30-day trial only if most of the firewalls are Sophos.</li></ul> |
| Fake servers in the tests | Yes | <ul><li>FortiOS and SFOS fakes, like `backend/tests/mesh_fake_server.py`.</li><li>They cover every action, the error answers (401 / 403 / 405; Sophos 502 / 526 / 534 / 599), the lockout and a pin mismatch.</li></ul> |

## 8. Questions for the user
If the user says "start" without answers, the suggested default in brackets is built and can be changed later in the dashboard.

**The user's answers (19 Oct 2026):**
- **1 (firewall count, Sophos model, HA, admin login, which box is 192.168.5.1):** the firewall team answers these.
- **2 (who may block):** the super admins, and staff a super admin authorises (the `firewall.block` right).
- **3 (rules staff may switch):** only the rules a super admin allows for staff (per rule, per staff member or role).
- **4–10:** the defaults: guided reboot steps; the FortiGate backup token is OK; Sophos backups to an FTP drop box; the change window weeknights 00:15–08:00 and weekends; blocks last 24 h for internal IPs, until removed for outside ones; assumed not centrally managed; no website categories in Phase 4.
- **11 (2FA for super admins):** recommended but optional.
- **12–16 (protected IPs, the static IP and port-forward, who manages the firewall):** open; 12 starts empty (added in Settings), 13–16 go to the firewall team.

1. **The firewalls:**
   - How many FortiGates and how many Sophos boxes?
   - The Sophos model and SFOS version.
   - Any HA pairs?
   - Who holds the admin login?
   - Which box is 192.168.5.1?
   - *(No default: these are needed. Phase 4 starts read-only with whichever login arrives first.)*
2. **Who may block?** *(Default: super admins, plus staff with `firewall.block` for outside addresses and normal PCs. Protected devices: super admins only.)*
3. **Rules staff may switch** (e.g. guest Wi-Fi, a "YouTube allowed" rule)? *(Default: none until a super admin marks one.)*
4. **FortiGate reboot from Orbit:** with the separate reboot login, or guided steps only? *(Default: guided steps until the Phase 4 demo, then the reboot login if the user agrees.)*
5. **A FortiGate `super_admin` token for the nightly backup: OK?** *(Default: yes. It is used only by the nightly job, with trusted host 192.168.5.67/32.)*
6. **Sophos backups:** FTP drop box (one admin step) or a mailbox? *(Default: FTP drop box.)*
7. **Change window** for reboots and for switching other rules. *(Default: weeknights 00:15–08:00 and weekends. Freeze for Muhurat trading and similar special days.)*
8. **Block expiry.** *(Default: internal IPs 24 hours; outside IPs and sites until removed.)*
9. **Is any box managed by FortiManager, FortiGate Cloud or Sophos Central?** *(Default: assumed not. Orbit checks and warns.)*
10. **Website lists or categories on the firewalls** (Phase 3 row 15)? Which licences do the boxes have (FortiGuard web filtering / Sophos Web Protection)? *(Default: not in Phase 4. Single sites are blocked by name only.)*
11. **Will both super admins turn on 2FA** before firewall control goes live? *(Default: recommended. Step-up with the password still works without it.)*
12. **Admin PCs, and the brokers' / exchanges' server IPs,** for the protected list. *(Default: empty; added later in Settings.)*
13. **(6 Oct) Which office static IP may carry Orbit's port-forward?** Is 115.241.72.138 (where the Orbit host goes out) one of the 15 static IPs? *(No default: needed for §3.7.)*
14. **(6 Oct) The port-forward by hand now, or wait for the "Publish" button?** *(Default: by hand now, so outside PCs work at once; the button takes it over later.)*
15. **(6 Oct) Limit the port-forward to known branch IPs, or open it to all?** *(Default: open to all, because branch and broadband IPs change; the agent-only listener, `psk-only`, install codes and approval protect it.)*
16. **(6 Oct) Who manages the office firewall, and may they switch on HTTPS admin access for 192.168.5.67** (it didn't answer on the usual ports)? *(No default.)*

## Sources
**Fortinet:**
- [REST API admin and trusthost](https://docs.fortinet.com/document/fortigate/7.4.0/administration-guide/399023)
- [Trusthost before 7.4.1](https://community.fortinet.com/fortigate-3/technical-tip-system-admin-s-trusthost-setting-takes-precedence-over-system-api-user-s-trusthost-98727)
- [Minimum permissions (reboot, global backup)](https://community.fortinet.com/fortigate-3/technical-tip-minimum-permissions-for-fortigate-operations-209328)
- [Backup needs POST from 7.6](https://community.fortinet.com/fortigate-3/troubleshooting-tip-resolving-405-method-not-allowed-error-when-generating-system-backup-via-api-on-fortigate-7-6-0-217301)
- [FG-IR-24-268](https://www.fortiguard.com/psirt/FG-IR-24-268)
- [`access_token` in URLs off from 7.4.5](https://community.fortinet.com/fortinac-f-57/technical-tip-how-to-fix-rest-api-failure-218848)
- [/logincheck in 7.6.3](https://community.fortinet.com/fortigate-3/troubleshooting-tip-fortios-v7-6-3-logincheck-no-longer-returns-a-session-cookie-227837)
- [Empty address groups (7.2)](https://docs.fortinet.com/document/fortigate/7.2.0/new-features/128474)
- [Transactions (7.4.1)](https://docs.fortinet.com/document/fortigate/7.4.0/new-features/174532/view-batch-transaction-commands-through-the-rest-api-7-4-1)
- [Monitor API: reboot, backup, ban list, generate-key](https://ansible-galaxy-fortios-docs.readthedocs.io/en/main/fortios_monitor.html)
- [Monitor facts: policy-lookup, router, HA, ARP, DHCP, current admins](https://ansible-galaxy-fortios-docs.readthedocs.io/en/galaxy-2.1.6/fortios_monitor_fact.html)
- [accprofile groups](https://ansible-galaxy-fortios-docs.readthedocs.io/en/main/gen/fortios_system_accprofile.html)
- [Add a member to an address group](https://community.fortinet.com/support-forum-92/rest-api-to-add-address-object-to-group-38348)
- [Policy move (third party)](https://hfortix-fortios.readthedocs.io/en/latest/guides/reordering-objects.html)
- [Session re-check on policy changes](https://docs.fortinet.com/document/fortigate/6.4.0/best-practices/821523/policy-configuration)
- [FortiGate-VM evaluation licence](https://docs.fortinet.com/document/fortigate/7.4.2/administration-guide/441460)

**Sophos:**
- [XML API basics](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/apiContentPage.html)
- [IPHost](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/system/host%20and%20services/iphost/operations/AddIPHost&EditIPHost.html)
- [Backup now](https://docs.sophos.com/nsg/sophos-firewall/21.0/api/system/backup%20%26%20firmware/backuprestore/operations/ScheduleBackup&ScheduleBackupNow.html)
- [Firewall rule position](https://sophosfirewall-ansible.readthedocs.io/en/stable/sfos_firewall_rule_module.html)
- [Device access profiles](https://sophosfirewall-ansible.readthedocs.io/en/latest/sfos_device_access_profile_module.html)
- [API setup and the Central override](https://sophosfirewall-ansible.readthedocs.io/en/latest/docsite/setup.html)
- [SDK](https://github.com/sophos/sophos-firewall-sdk)
- [v22 REST API](https://docs.sophos.com/nsg/sophos-firewall/rest-api/)
- [v22 API access (partner KB)](https://www.avanet.com/en/kb/sophos-firewall-api-zugriff-absichern/)
- [No reboot in the API (third party)](https://www.powershellgallery.com/packages/SophosFirewall.Administration/1.4.0)
- [Central backups](https://docs.sophos.com/central/customer/help/en-us/ManageYourProducts/GlobalSettings/ProductsServices/FirewallBackup/)
- [Central export API](https://www.avanet.com/en/kb/sophos-firewall-central-api-configuration-import-export/)
- [SFOS MIB](https://mibs.observium.org/mib/SFOS-FIREWALL-MIB/)
- [Home Edition](https://community.sophos.com/sophos-xg-firewall/f/recommended-reads/137737/sophos-firewall-home)
- [Virtual appliances](https://docs.sophos.com/nsg/sophos-firewall/21.0/help/en-us/webhelp/onlinehelp/VirtualAndSoftwareAppliancesHelp/)
- [UTM 9 end of life](https://www.avanet.com/en/blog/sophos-utm-end-of-life-2026/)

**Other:**
- [MCX hours by season](https://www.icicidirect.com/ilearn/currency-commodity/articles/mcx-revision-in-trading-hours-from-march-09-2026)
