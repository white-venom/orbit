# 04: Firewall prep (FortiGate 40F + Sophos XGS)

Each firewall needs 5 tasks. The Orbit host IP is **192.168.5.67**. The firewall will see the VM's traffic coming from this IP (VirtualBox NAT).

| # | Task | Why |
|---|---|---|
| 1 | Allow rule: agent subnets → 192.168.5.67, TCP 8443 + 10051 | So the PC agents can reach Orbit |
| 2 | SNMPv3 read-only (authPriv), queries only from 192.168.5.67 | CPU, memory, sessions, uptime, WAN traffic, VPN tunnels (req 10). **This alone gives the Phase 1 stats.** |
| 3 | API admin with a read-only profile, trusted host 192.168.5.67 | Optional in Phase 1: the *Test* button checks the login and reads model/firmware |
| 4 | API control account (in phase 4) | Block IP, rule toggle, backup |
| 5 | Syslog → 192.168.5.67 UDP 514, **with traffic and web filter logs** | "Threats blocked 24h", VPN up/down and admin events, and **data used per site** (Devices → a PC → Network → Sites, and Network → Internet usage) |

- Keep all passwords/tokens in the password manager.
  - SNMPv3 user and passwords go into **Orbit** (*Firewalls → Add/Edit*). Orbit creates the firewall's Zabbix host with them (secret host macros, see `infra/zabbix/README.md` → "Firewalls"); nobody types them into Zabbix.
  - The API login goes into **Orbit** (*Firewalls → Add/Edit*), where it is stored encrypted and never shown again.
- Below, replace each `<...>` with your own values.
- Nothing here is opened on the WAN side.

## Orbit's "Add firewall" form, field by field (added 2026-10-06)
*Firewalls → Add firewall.* Only the top four are required; the rest can be added later with **Edit**. Order: the firewall admin does steps 2 and 3 below (and 5 for syslog) → you fill in the form → **Test connection**. Saving the SNMPv3 settings makes Orbit create the firewall's Zabbix host (`orbit-fw-<id>`, template "FortiGate by SNMP" / "Orbit Sophos SFOS by SNMP"); the stats come from there.

| Field | Required? | What it is | Where to get it |
|---|---|---|---|
| **Name** | **Yes** (up to 120 characters) | Your name for the box, e.g. `HO-FGT-01` | You choose it. Best: the firewall's hostname (FortiGate: *Dashboard → System Information → Hostname*, or CLI `get system status`). Orbit finds the box's Zabbix host by its SNMP IP, or else by this name. |
| **Brand** | **Yes** | FortiGate or Sophos | The box's label or login page. It can't be changed later (remove and add again). 192.168.5.1 is a FortiGate (Fortinet network card). |
| **Model** | No | e.g. `40F`, `XGS 2100` | The label, or *Dashboard → System Information*. **Test connection** fills it in when an API login is saved. |
| **Management IP** | **Yes** | The firewall's **LAN** address that Orbit (192.168.5.67) reaches | The PCs' default gateway on that LAN (`ipconfig` → Default Gateway), e.g. `192.168.5.1`. Never a public IP. |
| **Branch** | Yes for staff limited to branches; super admins may leave "No branch" (better: pick it) | Where the box stands | Head office or the branch. |
| **SNMPv3 username** | No (needed for the stats: CPU, memory, sessions, WAN traffic, VPN) | The read-only SNMP user | Made by the firewall admin, step 2 (`orbit`). FortiGate GUI: *System → SNMP → SNMP v3 → Create New*. Sophos: *Administration → SNMP → SNMPv3 user*. |
| **Auth protocol** | With SNMP | How the SNMP login is checked | Same as on the firewall: **SHA256** (step 2). |
| **Auth password** | With SNMP (8+ characters) | SNMP password 1 | Chosen by the firewall admin in step 2. |
| **Privacy protocol** | With SNMP | How SNMP data is encrypted | Same as on the firewall. The guide's FortiGate setting is **AES256** → "AES-256". A FortiGate or Sophos set to plain **"AES"** → "AES-128 (shown as "AES")" in Orbit. A mismatch shows as "could not decrypt" in Test connection. |
| **Privacy password** | With SNMP (8+ characters) | SNMP password 2 | Chosen in step 2. |
| **API username** | Sophos only, with an API login | The read-only API admin | Step 3 (`orbit-ro`). |
| **API token** (FortiGate) / **API password** (Sophos) | No (needed for Test connection, the firewall panel and, later, control) | The read-only API key | FortiGate: step 3, *System → Administrators → Create New → REST API Admin* (read-only profile, trusted host 192.168.5.67/32); the key is shown **once**. Sophos: the `orbit-ro` admin's password. **Read-only only for now:** the control login comes with Phase 4. |
| **API port** | No (empty = 443 FortiGate, 4444 Sophos) | The firewall's HTTPS admin port | FortiGate: *System → Settings → Administration Settings → HTTPS port* (CLI `get system global`, the `admin-sport` line). **The LAN interface must allow HTTPS admin access from 192.168.5.67** (*Network → Interfaces → the LAN port → Administrative Access → HTTPS*); on 6 Oct the HO box didn't answer on 443, 80, 4444, 8443 or 10443 from 192.168.5.67. |
| **Certificate SHA-256** | No, but recommended | Pins the firewall's self-signed certificate | Open `https://<management IP>` (Sophos: `:4444`) on a LAN PC → the certificate → **SHA-256 fingerprint**, copy it (colons, spaces, upper or lower case and a "SHA256 Fingerprint=" label are all fine; not the SHA-1 one). **Test connection** also shows the fingerprint it saw. |
| **WAN ports** (link a line) | No | Which internet line is plugged into which firewall port | Add the lines on the **Lines** page first. The port name: FortiGate *Network → Interfaces* (`wan1`, `wan2`), Sophos `Port2`… |

After **Add firewall**: **Test connection** should say "SNMP OK" (Zabbix polls the new host within a minute) and "FortiOS API OK: FortiGate 40F, v7.x…". What the dashboard shows today: stats, model and firmware. The firewall's IPs, port-forwards and open ports come with the read-only firewall panel (`docs/project/PHASE4-PLAN.md` §3.6).

### When Test connection fails (added 2026-10-12)
Test connection and the firewall card give one line for SNMP and one for the API, naming the cause and what to ask the firewall team for. 192.168.5.67 below is the address the firewall sees Orbit come from (`ORBIT_FIREWALL_SOURCE_IP`).

| Orbit says | Ask the firewall / network team |
|---|---|
| No SNMP answer … (timeout) | Allow SNMP from 192.168.5.67: SNMP admin access on the interface with the management IP, 192.168.5.67 allowed for the SNMPv3 user (trusted host / local-in policy), UDP 161 open on any firewall in between |
| No network route from Orbit to … | A route and an allow rule from 192.168.5.67 to the management IP (UDP 161, TCP 443) |
| … does not know the SNMPv3 user | The exact SNMPv3 username (capital letters matter) |
| … rejected the SNMPv3 auth password or auth protocol (wrong digest) | The user's auth protocol (e.g. SHA-256); re-enter the auth password in Edit |
| … could not decrypt Orbit's SNMP request | The privacy protocol ("AES" = AES-128, "AES256" = AES-256); re-enter the privacy password |
| No answer from …:443 (timeout) / refused TCP 443 / closed the connection | HTTPS admin access from 192.168.5.67 on that interface, the HTTPS admin port (`admin-sport`), TCP 443 open on any firewall in between |
| The HTTPS certificate … does not match the saved SHA-256 fingerprint | Which certificate the HTTPS admin page uses and its SHA-256 (both fingerprints are shown; nothing was sent) |
| … did not accept the API token (HTTP 401) | Check or re-generate the REST API admin's key; its trusted hosts include 192.168.5.67 |
| … refused the API request (HTTP 403) | Add 192.168.5.67 to the REST API admin's trusted hosts; read access in its admin profile |
| … locked out 192.168.5.67 (HTTP 429) | Wait a few minutes, then test with the right token |
| … redirects / has no FortiOS REST API / answered with a web page | That port is not the HTTPS admin port (often the SSL-VPN portal): ask for the admin port and enter it as API port |

---

## FortiGate 40F (FortiOS 7.x, CLI)
Web UI → open **CLI console** at the top right, or use SSH. Note the hostname first: `get system status` → `Hostname` (this is the `devname` in syslog and a good Zabbix host name).

### 1. Allow rule (agents → Orbit)
```
config firewall address
    edit "orbit-host"
        set subnet 192.168.5.67 255.255.255.255
    next
end
config firewall service custom
    edit "orbit-zabbix"
        set tcp-portrange 10051
    next
    edit "orbit-https"
        set tcp-portrange 8443
    next
end
config firewall policy
    edit 0
        set name "agents-to-orbit"
        set srcintf "<PC interfaces/VLANs>"
        set dstintf "<192.168.5.x interface>"
        set srcaddr "<address group of PC subnets>"
        set dstaddr "orbit-host"
        set service "orbit-https" "orbit-zabbix"
        set schedule "always"
        set action accept
        set nat disable
        set logtraffic all
    next
end
```
- Add the same rule on the branch firewalls too (VPN interface → orbit-host).

### 2. SNMPv3 (read-only, authPriv)
```
config system snmp sysinfo
    set status enable
    set description "<site>"
    set location "<room/rack>"
end
config system snmp user
    edit "orbit"
        set status enable
        set queries enable
        set query-port 161
        set trap-status disable
        set security-level auth-priv
        set auth-proto sha256
        set auth-pwd <strong password 1, 8+ chars>
        set priv-proto aes256
        set priv-pwd <strong password 2, 8+ chars>
    next
end
config system interface
    edit "<LAN interface facing 192.168.5.x>"
        append allowaccess snmp
    next
end
```
**Trusted host for SNMP.** An SNMPv3 user has no source-IP list, so allow UDP 161 on the LAN interface only from Orbit with a local-in policy:
```
config firewall local-in-policy
    edit 0
        set intf "<LAN interface facing 192.168.5.x>"
        set srcaddr "orbit-host"
        set dstaddr "all"
        set service "SNMP"
        set schedule "always"
        set action accept
    next
    edit 0
        set intf "<LAN interface facing 192.168.5.x>"
        set srcaddr "all"
        set dstaddr "all"
        set service "SNMP"
        set schedule "always"
        set action deny
    next
end
```
- Do **not** add `snmp` to `allowaccess` on a WAN interface.
- In Orbit (*Firewalls → Edit → SNMPv3*): user `orbit`, auth **SHA-256**, privacy **AES-256** (if the firewall has `set priv-proto aes`, pick **AES-128**). Orbit creates the Zabbix host with the template **FortiGate by SNMP**.

### 3. API admin, read-only (optional in Phase 1)
```
config system accprofile
    edit "orbit_readonly"
        set secfabgrp read
        set ftviewgrp read
        set authgrp read
        set sysgrp read
        set netgrp read
        set loggrp read
        set fwgrp read
        set vpngrp read
        set utmgrp read
        set wanoptgrp read
        set wifi read
    next
end
config system api-user
    edit "orbit-ro"
        set comments "Orbit dashboard, read-only"
        set accprofile "orbit_readonly"
        set vdom "root"
        config trusthost
            edit 1
                set ipv4-trusthost 192.168.5.67 255.255.255.255
            next
        end
    next
end
execute api-user generate-key orbit-ro
```
- The printed key is shown **only once**. Copy it right away.
- Orbit calls only these read endpoints with `Authorization: Bearer <key>`: `GET /api/v2/monitor/system/status`, `/monitor/system/resource/usage`, `/monitor/vpn/ipsec`, `/monitor/system/interface`.
- HTTPS admin port: 443 by default (`get system global | grep admin-sport`). If it was changed, enter it as **API port** in Orbit.
- Certificate: the 40F uses its self-signed `Fortinet_GUI_Server` certificate, which fails normal verification. Open `https://<firewall IP>` from a LAN PC, view the certificate, copy its **SHA-256 fingerprint** and paste it as **API certificate SHA-256** in Orbit (it is pinned). The *Test* button also shows the fingerprint it saw, so you can compare. Installing a certificate from your own CA instead also works (no pin needed).

In Orbit (*Firewalls → Add*): brand `fortigate`, `mgmt_ip` = the LAN IP, **API token** = the key, API username empty.

### 4. API control account (create in phase 4)
- Create `orbit-rw` the same way. In its profile set `fwgrp read-write` and `sysgrp read-write`, the rest read. Same trusted host 192.168.5.67.

### 5. Syslog
```
config log syslogd setting
    set status enable
    set server "192.168.5.67"
    set port 514
    set mode udp
    set facility local7
    set format default
    set source-ip <the firewall's LAN IP facing 192.168.5.x>
end
config log syslogd filter
    set severity information
    set forward-traffic enable
    set local-traffic disable
    set multicast-traffic disable
    set sniffer-traffic disable
    set anomaly enable
end
```
- `format default` gives the `key="value"` lines Orbit parses (`devname=`, `devid=`, `type=traffic|utm|event`, `subtype=`, `action=`).
- UTM logs (IPS, antivirus, anomaly) are only written when the firewall policies use those security profiles **with logging on** (policy → *Log allowed traffic: Security events*).
- `forward-traffic enable` sends the traffic logs (one line per finished session with `srcip`, `dstip`, `sentbyte`, `rcvdbyte`, and the site's `hostname` when a security profile inspects it). Orbit adds them up per device, day and site ("data used per site"). They go to their own files in the VM (`usage/`, kept 3 days); only the totals are kept in Orbit's database (90 days).

#### 5a. Data used per site (traffic + web filter logs)
Orbit needs, for the policies that let the office out to the internet (LAN → WAN, and branch LAN → WAN):
1. **Log all sessions** on those policies (not only security events):
   ```
   config firewall policy
       edit <id of each LAN-to-internet policy>
           set logtraffic all
       next
   end
   ```
   GUI: *Policy & Objects → Firewall Policy → edit → Logging Options → Log Allowed Traffic: All Sessions*.
2. **Site names.** A traffic log carries the site's host name only when the policy inspects the connection. Put a **web filter profile** (the `default` one is fine) and the **`certificate-inspection`** SSL profile on those policies, and let the web filter log every URL it allows:
   ```
   config webfilter profile
       edit "default"
           set log-all-url enable
       next
   end
   ```
   Orbit matches each web filter log to its session (`sessionid`), so every session gets its site name. Without a profile the site shows as the destination IP.
3. **Long downloads** (optional, FortiOS 7.4.2+): interim logs every ~2 minutes with the bytes since the previous log, so a download that runs past midnight is split over both days:
   ```
   config log setting
       set long-live-session-stat enable
   end
   ```
- Volume: about one log line per connection. For ~150 PCs expect a few hundred MB of raw log per day inside the VM; the backend reads the new lines every 5 minutes.
- Sources: FortiOS log message reference, traffic log fields `sentbyte` / `rcvdbyte` / `hostname` (https://docs.fortinet.com/document/fortigate/7.0.0/fortios-log-message-reference/357866/log-message-fields); session end vs. interim logs (https://community.fortinet.com/t5/FortiGate/Technical-Tip-Notes-on-Traffic-log-generation-and-logging/ta-p/189711, https://docs.fortinet.com/document/fortigate/7.4.4/administration-guide/285753/log-fields-for-long-live-sessions); web filter log fields (https://docs.fortinet.com/document/fortigate/6.2.0/fortios-log-message-reference/400992/webfilter-log-support-for-cef).

---

## Sophos XGS (SFOS v20/v21, Web admin)
> If the model turns out to be **SG / UTM 9**, it has been end-of-life since 30-06-2026. It should be replaced (UTM 9 has a different MIB and API; the template below won't work).

### 1. Allow rule
1. *Rules and policies → Firewall rules → Add firewall rule*
2. Name `agents-to-orbit`. Source zones: LAN (+ VPN). Source networks: PC subnets.
3. Destination zone: the zone where 192.168.5.67 is. Destination network: new host `orbit-host` = 192.168.5.67.
4. Services: new services `orbit-https` (TCP 8443) and `orbit-zabbix` (TCP 10051).
5. Action: Accept. Log firewall traffic: on. **Do not create a linked NAT rule** (no masquerade).

### 2. SNMPv3
1. *Administration → SNMP* → **SNMP agent**: enable, fill in name/location/contact. Download the MIB from the same page if you want to browse it.
2. *SNMPv3 user → Add*:
   - Username `orbit`
   - **Accept queries from the hosts:** 192.168.5.67 (this is the trusted host)
   - Send traps to the hosts: empty (Orbit doesn't use traps yet)
   - Authorization algorithm: the strongest listed (**SHA256**, else SHA), password 1
   - Encryption algorithm: **AES**, password 2
3. *Administration → Device access*: tick **SNMP** only for the **LAN** zone (the zone that reaches 192.168.5.67). Also tick **Ping/Ping6** for LAN, so Zabbix's ICMP check works.
- In Orbit (*Firewalls → Edit → SNMPv3*): user `orbit`, the same algorithms (Sophos "AES" = **AES-128**). Orbit creates the Zabbix host with the template **Orbit Sophos SFOS by SNMP** (import `infra/zabbix/orbit-sophos-sfos-snmp.yaml` once first).

### 3. API admin, read-only (optional in Phase 1)
1. *Profiles → Device access → Add*: `Orbit read-only`. Set every area to **Read-only**.
2. *Authentication → Users → Add*: user type **Administrator**, username `orbit-ro`, profile `Orbit read-only`, strong password.
3. *Backup & firmware → API*: **API configuration: enable**. **Allowed IP address: 192.168.5.67** (the trusted host). Save.
4. Orbit sends only a `<Login>` request to `https://<firewall IP>:4444/webconsole/APIController` (read-only; the reply's API version shows the SFOS release).
5. Certificate: the admin console uses the self-signed `ApplianceCertificate`. Open `https://<firewall IP>:4444` from a LAN PC, copy the certificate's **SHA-256 fingerprint** and paste it as **API certificate SHA-256** in Orbit.

In Orbit (*Firewalls → Add*): brand `sophos`, `mgmt_ip` = the LAN IP, **API username** `orbit-ro`, **API token** = its password, API port empty (4444) unless the admin port was changed.

### 4. API control account (in phase 4)
- Create `orbit-rw` the same way. Give its profile read-write on firewall rules + system.

### 5. Syslog
1. *System services → Log settings → Add* (Syslog server):
   - Name `orbit`
   - IP 192.168.5.67
   - Port 514, UDP (no TLS)
   - Facility `DAEMON`, severity `Information`
   - Format: **Device standard format** (the `key="value"` lines Orbit parses: `device_name=`, `device_serial_id=`, `log_type=`, `log_subtype=`)
2. In the Log settings table, tick these for the `orbit` column: System events, Admin events, VPN, **IPS**, **ATP**, **Anti-virus**, **Firewall → Firewall rules** (allowed and denied: the allowed ones carry the bytes) and **Content filtering → Web filter**.
3. **Data used per site:** on the firewall rules that let the office out to the internet (*Rules and policies → Firewall rules → edit*):
   - tick **Log firewall traffic** (each connection is logged when it starts and, with `bytes_sent` / `bytes_received`, when it ends);
   - set a **Web policy** (e.g. *Default workplace policy* or *Allow all*): the web filter logs name the site (`domain`) of each connection (`con_id`). Without it the site shows as the destination IP. Blocked requests carry no bytes.
- Volume: about one log line per connection (two with the start log). The lines go to their own files in the VM (`usage/`, kept 3 days); only the totals are kept in Orbit's database (90 days).
- Sources: SFOS syslog guide, Firewall and Web filter log fields (https://docs.sophos.com/nsg/sophos-firewall/21.0/syslog/index.html); Log settings (https://docs.sophos.com/nsg/sophos-firewall/22.0/help/en-us/webhelp/onlinehelp/AdministratorHelp/SystemServices/LogSettings/index.html); real sample lines of both formats (https://github.com/elastic/integrations/tree/main/packages/sophos/data_stream/xg/_dev/test/pipeline).

---

## Check (done by the Orbit person)
- Orbit: *Firewalls → the firewall → Test*. The first test after saving the SNMPv3 settings creates the Zabbix host if it is missing (`orbit-fw-<id>`); test again a minute later. Expected: "SNMP OK." and, if an API login is saved, "FortiOS API OK: FortiGate 40F, v7.x…" / "SFOS API OK: login accepted…". Anything else: see "When Test connection fails" above.
- Zabbix (optional check): host "Firewall <name>" in `Orbit/Firewalls`. After 5–10 minutes *Latest data* shows the interfaces (tag `interface`) and VPN tunnels.
- In Orbit (*Firewalls → Edit → WAN ports*), link each line and set its **port** to the interface name Zabbix shows (e.g. `wan1`, `Port2`). The line then gets its traffic from that port.
- Check syslog in the VM:
  ```
  orbit-compose exec syslog tail -f /var/log/orbit-syslog/fw-$(date +%F).log
  orbit-compose exec syslog ls /var/log/orbit-syslog/by-firewall/
  orbit-compose exec syslog tail -n 5 /var/log/orbit-syslog/usage/usage-$(date +%F).log   # traffic + web filter logs
  ```
- After a deploy that changed `infra/syslog/syslog-ng.conf`: `orbit-compose exec syslog syslog-ng --syntax-only`, then `orbit-compose restart syslog`.
- Data used per site: within 5–10 minutes a PC's *Network → Sites* card lists sites, and *Network → Internet usage* shows the top sites and devices. "No firewall traffic logs yet" there means no traffic log line has been counted: check the policy logging (5a / Sophos step 3) and the `usage/` file above.
- From a test PC: `Test-NetConnection 192.168.5.67 -Port 10051` → `TcpTestSucceeded : True`
