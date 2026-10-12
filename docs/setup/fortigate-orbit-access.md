# FortiGate FG-60F: let Orbit reach it (about 10 minutes)

**Problem.** The Orbit server (**192.168.5.67**) must manage the FortiGate FG-60F (FortiOS 7.x), whose management IP is **192.168.22.200**. Today 192.168.5.67 gets no ping and no TCP 443 from it. The server has one route to that network: the default route via 192.168.5.1.

Everything stays inside the office network: no internet, no VPN, nothing opened on a WAN port.

Pick **one** way to open access (A or B), then do steps 1 to 4 (API, SNMP, syslog, send back).
Replace each `<...>` with your own value. Never write passwords or tokens in a chat or an email. Give them to the Orbit admin in person or through the password manager.

---

## A. The simplest: manage it on the 192.168.5.x side (recommended)
Orbit already reaches 192.168.5.x. If the FortiGate has an interface in that network (for example **192.168.5.1**), use that address as the management IP. No route, no new policy.

1. Find the interface. GUI: *Network -> Interfaces*, look for the one with an address like 192.168.5.x. CLI: `get system interface physical`.
2. Add HTTPS and SNMP to its admin access, **keeping the values it already has** (`append` does that; do not use `set`, it replaces them):
   ```
   config system interface
       edit "<interface with 192.168.5.x>"
           append allowaccess https snmp
       next
   end
   ```
   GUI: *Network -> Interfaces -> that interface -> Administrative Access*: tick **HTTPS** and **SNMP**, keep the others as they are. (Ping is useful too.)
3. Only Orbit should use it. Add a local-in policy so other PCs on that network cannot reach the admin page:
   ```
   config firewall address
       edit "orbit-host"
           set subnet 192.168.5.67 255.255.255.255
       next
   end
   config firewall local-in-policy
       edit 0
           set intf "<interface with 192.168.5.x>"
           set srcaddr "orbit-host"
           set dstaddr "all"
           set service "HTTPS" "SNMP"
           set schedule "always"
           set action accept
       next
   end
   ```
   Do not add a deny rule here if other admins already manage the box from this network. Ask first.
4. Test from the Orbit server (see "How to check"): `.\Test-OrbitFirewall.ps1 -Address 192.168.5.1`.

Tell the Orbit admin the management IP to use (for example 192.168.5.1).

---

## B. Keep 192.168.22.200 (needs a route and the admin ports opened)
Use this only if the 192.168.5.x side is not possible. The packets go 192.168.5.67 -> 192.168.5.1 -> ... -> 192.168.22.200, and the answer must come back the same way.

1. **Route to 192.168.22.0/24.** On the device that is 192.168.5.1 (if it is not this FortiGate, do it there): a static route to **192.168.22.0/24** with the next hop that leads to the FG-60F. If 192.168.5.1 is this FortiGate and 192.168.22.200 is its own interface, no route is needed on this box.
   ```
   config router static
       edit 0
           set dst 192.168.22.0 255.255.255.0
           set gateway <next hop towards 192.168.22.200>
           set device "<outgoing interface>"
       next
   end
   ```
   GUI: *Network -> Static Routes -> Create New*.
2. **Return route on the FG-60F.** It must know how to answer 192.168.5.67: a route to 192.168.5.0/24 (or 192.168.5.67/32) via the interface or gateway on the path back. Without it you see ping and TCP leave but nothing return.
3. **Allow 192.168.5.67 to the management IP.** 192.168.22.200 is the firewall's own address, so access to it is controlled by the interface's admin access and a local-in policy (a normal "forward" policy alone is not enough for traffic to the box itself):
   ```
   config system interface
       edit "<interface that has 192.168.22.200>"
           append allowaccess https snmp ping
       next
   end
   config firewall address
       edit "orbit-host"
           set subnet 192.168.5.67 255.255.255.255
       next
   end
   config firewall local-in-policy
       edit 0
           set intf "<interface that has 192.168.22.200>"
           set srcaddr "orbit-host"
           set dstaddr "all"
           set service "HTTPS" "SNMP"
           set schedule "always"
           set action accept
       next
   end
   ```
4. **If 192.168.5.67 -> 192.168.22.200 crosses another firewall** (for example 192.168.5.1 is a different box), add a normal firewall policy on **that** box: source 192.168.5.67, destination 192.168.22.200, services **TCP 443** and **UDP 161** (and ICMP ping), action accept, NAT off, logging on.
   ```
   config firewall policy
       edit 0
           set name "orbit-to-fortigate-mgmt"
           set srcintf "<interface towards 192.168.5.x>"
           set dstintf "<interface towards 192.168.22.x>"
           set srcaddr "orbit-host"
           set dstaddr "<192.168.22.200 address object>"
           set service "HTTPS" "SNMP" "PING"
           set schedule "always"
           set action accept
           set nat disable
           set logtraffic all
       next
   end
   ```
5. Test from the Orbit server: `.\Test-OrbitFirewall.ps1 -Address 192.168.22.200`.

---

## 1. REST API admin (Orbit's login)
You **already created** a REST API admin and sent its token; Orbit already has it. **Don't create a new one and don't run `execute api-user generate-key`**: a new key replaces the old one and the token in Orbit stops working. Only add Orbit's server as a trusted host of the **existing** API admin (`<your-api-user>` = its name):
```
config system api-user
    edit "<your-api-user>"
        config trusthost
            edit 0
                set ipv4-trusthost 192.168.5.67 255.255.255.255
            next
        end
    next
end
```
- **Trusted host:** 192.168.5.67/32. GUI: *System -> Administrators -> (your REST API admin) -> Edit -> Trusted Hosts -> add 192.168.5.67/32*. (`edit 0` adds a new entry without touching the existing ones.)
- Only if you ever need a fresh API admin: full steps are in `docs/setup/04-firewall-prep.md` (step 3), and then send the new token to the Orbit admin.
- **Where the token's rights are set:** the **Administrator Profile** of that API admin (*System -> Admin Profiles*, CLI `config system accprofile`). Orbit's `orbit_readonly` profile is the one defined in step 3 of `04-firewall-prep.md`.
- **Read-only is enough** for stats (model, version, CPU, memory, interfaces, VPN).
- **Later, for the write buttons** (block an IP, turn a rule on or off, back up the config): a **second** admin `orbit-rw` with `fwgrp read-write` and `sysgrp read-write` (the rest read), same trusted host. Not needed now.
- The key is shown **once**. Copy it straight into the password manager.
- If the admin HTTPS port is not 443: `get system global | grep admin-sport`, and tell the Orbit admin.

## 2. SNMPv3 user (read-only)
```
config system snmp sysinfo
    set status enable
    set description "<site>"
    set location "<room/rack>"
end
config system snmp user
    edit "monitor_app"
        set status enable
        set queries enable
        set query-port 161
        set trap-status disable
        set security-level auth-priv
        set auth-proto sha256
        set priv-proto aes
        set source-ip <the firewall address Orbit queries>
    next
end
```
- You already created the SNMPv3 user **monitor_app** (SHA-256 + AES). **Keep it and its passwords**: only check the values above (`show system snmp user monitor_app`). Don't create a new user and don't change the protocols: Orbit is already set to SHA-256 + AES (AES-128, FortiOS `aes`). If you ever change to `aes256`, tell the Orbit admin so Orbit is changed to match.
- GUI: *System -> SNMP*: tick **SNMP Agent**, then open the SNMPv3 user **monitor_app** and check: queries enabled, port 161, Auth **SHA256**, privacy **AES**.
- Queries come only from **192.168.5.67**. That is enforced by the local-in policy in A3 or B3 (SNMP service, source `orbit-host`). An SNMPv3 user has no source list of its own.
- The interface Orbit reaches must have `snmp` in `allowaccess` (done in A2 or B3). Never add it to a WAN interface.

## 3. Syslog to Orbit
```
config log syslogd setting
    set status enable
    set server "192.168.5.67"
    set port 514
    set mode udp
    set facility local7
    set format default
    set source-ip <the firewall address that reaches 192.168.5.67>
end
```
- UDP 514 goes from the firewall to 192.168.5.67. If another firewall sits in between, allow it there as well.
- For traffic and web filter logs (data used per site) see `04-firewall-prep.md` step 5 and 5a.

## 4. What to send back to the Orbit admin
- [ ] The **management IP** to use (A: the 192.168.5.x address, B: 192.168.22.200)
- [ ] The **HTTPS admin port** (443 unless changed)
- [ ] Nothing new for the **API token**: Orbit uses the one you already sent. Only tell us if you made a new key.
- [ ] Nothing new for **SNMPv3**: the user monitor_app (SHA-256 + AES) you already sent is the one Orbit uses. Only tell us if you changed it.
- [ ] The firewall's **hostname** (`get system status`) and **model/firmware** (expected: FortiGate 60F, v7.x)
- [ ] The **WAN 3 address**. The one in the note, "12521.123.234", is not a valid IP address (an IPv4 address is four numbers from 0 to 255, like 203.0.113.45). Please send it again, with the WAN 1 and WAN 2 addresses and the interface names (`wan1`, `wan2`, ...).
- [ ] Confirmation that syslog is enabled

## How to check it worked
**1. The script (anyone, on the Orbit server, no admin, nothing to install).** Copy `infra\tools\Test-OrbitFirewall.ps1` to the server and run it in Windows PowerShell:
```
.\Test-OrbitFirewall.ps1 -Address 192.168.5.1
.\Test-OrbitFirewall.ps1 -Address 192.168.22.200
.\Test-OrbitFirewall.ps1 -Address 192.168.5.1 -Api
```
- It checks ping, TCP 443, the TLS handshake and the certificate's SHA-256 (add `-Fingerprint "AA:BB:..."` to compare with the one on the firewall's certificate; colons and upper/lower case do not matter).
- With `-Api` it asks for the API token (hidden; not shown, not saved) and reads the system status. It says in words: works, bad token (401), this PC is not a trusted host (403), or no answer.
- The last line is the **VERDICT**: who must fix what. If your Windows blocks scripts, run it with `powershell -ExecutionPolicy Bypass -File .\Test-OrbitFirewall.ps1 -Address ...`.
- Offline self-test of the script itself: `.\Test-OrbitFirewall.ps1 -SelfTest`.

**2. Orbit (Orbit admin).** *Firewalls -> Add/Edit* the FortiGate (brand `fortigate`, management IP from step 4, API token, SNMPv3 data, certificate SHA-256) -> **Test connection**. Expected: "FortiOS API OK: FortiGate 60F, v7.x..." and, once the Zabbix host exists, "SNMP OK".

**3. Syslog.** On the Orbit VM: `orbit-compose exec syslog tail -f /var/log/orbit-syslog/fw-$(date +%F).log` shows lines with `devname=` of this firewall.
