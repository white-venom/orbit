# 04: Firewall prep (FortiGate 40F + Sophos XGS)

Each firewall needs 5 tasks. The Orbit host IP is **192.168.5.67**. The firewall will see the VM's traffic coming from this IP (VirtualBox NAT).

| # | Task | Why |
|---|---|---|
| 1 | Allow rule: agent subnets → 192.168.5.67, TCP 8443 + 10051 | So the PC agents can reach Orbit |
| 2 | SNMPv3 read-only, only from 192.168.5.67 | CPU, sessions, WAN stats (req 10) |
| 3 | API account read-only, trusted host 192.168.5.67 | Interfaces, routes, subnet list |
| 4 | API account control (in phase 4) | Block IP, rule toggle, backup |
| 5 | Syslog → 192.168.5.67 UDP 514 | Events, VPN up/down, threats |

- Keep all passwords/tokens in the password manager. You will enter them in the Orbit dashboard later (*Firewalls → Add*), where they are stored encrypted.
- Below, replace each `<...>` with your own values.

---

## FortiGate 40F (FortiOS 7.x, CLI)
Web UI → open **CLI console** at the top right, or use SSH.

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
end
config firewall policy
    edit 0
        set name "agents-to-orbit"
        set srcintf "<PC interfaces/VLANs>"
        set dstintf "<192.168.5.x interface>"
        set srcaddr "<address group of PC subnets>"
        set dstaddr "orbit-host"
        set service "HTTPS" "orbit-zabbix"
        set schedule "always"
        set action accept
        set nat disable
        set logtraffic all
    next
end
```
- Add the same rule on the branch firewalls too (VPN interface → orbit-host).

### 2. SNMPv3
```
config system snmp sysinfo
    set status enable
end
config system snmp user
    edit "orbit"
        set notify-hosts 192.168.5.67
        set security-level auth-priv
        set auth-proto sha256
        set auth-pwd <strong password 1>
        set priv-proto aes256
        set priv-pwd <strong password 2>
    next
end
config system interface
    edit "<192.168.5.x interface>"
        append allowaccess snmp
    next
end
```
- Do **not** open SNMP on the WAN interface.

### 3. API read-only account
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
end
config log syslogd filter
    set severity information
    set forward-traffic disable
    set local-traffic disable
end
```
- `forward-traffic` can be turned on later. It creates a lot of volume, so it is off for now.
- Note the firewall's `devname` (`get system status` → Hostname). Orbit identifies the firewall in syslog by this name.

---

## Sophos XGS (SFOS v20/v21, Web admin)
> If the model turns out to be **SG / UTM 9**, it has been end-of-life since 30-06-2026. It should be replaced.

### 1. Allow rule
1. *Rules and policies → Firewall rules → Add firewall rule*
2. Name `agents-to-orbit`. Source zones: LAN (+ VPN). Source networks: PC subnets.
3. Destination zone: the zone where 192.168.5.67 is. Destination network: new host `orbit-host` = 192.168.5.67.
4. Services: HTTPS + new service `orbit-zabbix` (TCP 10051).
5. Action: Accept. Log firewall traffic: on. **Do not create a linked NAT rule** (no masquerade).

### 2. SNMPv3
1. *Administration → SNMP* → Agent: enable. Fill in the name/location.
2. *SNMPv3 user → Add*:
   - User `orbit`
   - Authentication: SHA (the strongest option available)
   - Encryption: AES
   - Strong passwords for both
   - Allowed hosts / trap host: 192.168.5.67
3. *Administration → Device access*: tick SNMP only on the **LAN** zone.

### 3. API read-only account
1. *Profiles → Device access → Add*: `Orbit read-only`. Everything **Read-only**.
2. *Authentication → Administrators → Add*: user `orbit-ro`, profile `Orbit read-only`, strong password.
3. *Backup & firmware → API*: **enable API configuration**. Allowed IP address: **192.168.5.67**.
4. Orbit uses the XML API `/webconsole/APIController` with this user/password, through the official Python SDK (`sophos-firewall-sdk`).

### 4. API control account (in phase 4)
- Create `orbit-rw` the same way. Give its profile read-write on firewall rules + system.

### 5. Syslog
1. *System services → Log settings → Add* (Syslog server):
   - Name `orbit`
   - IP 192.168.5.67
   - Port 514, UDP
   - Facility `DAEMON`, severity `Information`
   - Format: *Device standard format*
2. In the Log settings table, tick these for the `orbit` column: System events, Admin events, VPN, IPS/ATP, Firewall (only "denied").

---

## Check (done by the Orbit person)
- Zabbix: create an SNMPv3 host and click *Test*. The firewall's CPU/uptime should appear.
- Check syslog in the VM:
  ```
  orbit-compose exec syslog tail -f /var/log/orbit-syslog/fw-$(date +%F).log
  ```
- From a test PC: `Test-NetConnection 192.168.5.67 -Port 10051` → `TcpTestSucceeded : True`
