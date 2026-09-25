# 04: Firewall prep (FortiGate 40F + Sophos XGS)

Har firewall pe 5 kaam hain. Orbit host ki IP **192.168.5.67** hai. Firewall ko VM ka traffic isi IP se aata dikhega (VirtualBox NAT).

| # | Kaam | Kyun |
|---|---|---|
| 1 | Allow rule: agent subnets → 192.168.5.67, TCP 443 + 10051 | PCs ke agents Orbit tak pahunche |
| 2 | SNMPv3 read-only, sirf 192.168.5.67 se | CPU, sessions, WAN stats (req 10) |
| 3 | API account read-only, trusted host 192.168.5.67 | Interfaces, routes, subnet list |
| 4 | API account control (phase 4 mein) | Block IP, rule toggle, backup |
| 5 | Syslog → 192.168.5.67 UDP 514 | Events, VPN up/down, threats |

- Sab passwords/tokens password manager mein rakho. Ye baad mein Orbit dashboard mein daalne hain (*Firewalls → Add*), aur wahan encrypted store hote hain.
- Neeche `<...>` wali jagah apni values daalo.

---

## FortiGate 40F (FortiOS 7.x, CLI)
Web UI → top-right **CLI console** kholo, ya SSH karo.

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
        set srcintf "<PC wale interfaces/VLANs>"
        set dstintf "<192.168.5.x wala interface>"
        set srcaddr "<PC subnets ka address group>"
        set dstaddr "orbit-host"
        set service "HTTPS" "orbit-zabbix"
        set schedule "always"
        set action accept
        set nat disable
        set logtraffic all
    next
end
```
- Branch firewalls pe bhi yahi rule lagao (VPN interface → orbit-host).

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
    edit "<192.168.5.x wala interface>"
        append allowaccess snmp
    next
end
```
- WAN interface pe SNMP **mat** kholo.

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
- Jo key print ho, wo **sirf ek baar** dikhti hai. Turant copy karo.

### 4. API control account (phase 4 mein banana)
- Same tarike se `orbit-rw` banao. Profile mein `fwgrp read-write` aur `sysgrp read-write`, baaki read. Trusted host wahi 192.168.5.67.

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
- `forward-traffic` baad mein on kar sakte hain. Ye bahut volume banata hai, isliye abhi off rakha hai.
- Firewall ka `devname` yaad rakho (`get system status` → Hostname). Orbit syslog mein firewall ko isi naam se pehchanta hai.

---

## Sophos XGS (SFOS v20/v21, Web admin)
> Agar model **SG / UTM 9** nikle to wo 30-06-2026 se end-of-life hai. Replace karna chahiye.

### 1. Allow rule
1. *Rules and policies → Firewall rules → Add firewall rule*
2. Name `agents-to-orbit`. Source zones: LAN (+ VPN). Source networks: PC subnets.
3. Destination zone: jahan 192.168.5.67 hai. Destination network: naya host `orbit-host` = 192.168.5.67.
4. Services: HTTPS + naya service `orbit-zabbix` (TCP 10051).
5. Action: Accept. Log firewall traffic: on. **Linked NAT rule mat banao** (masquerade nahi).

### 2. SNMPv3
1. *Administration → SNMP* → Agent: enable. Name/location bharo.
2. *SNMPv3 user → Add*:
   - User `orbit`
   - Authentication: SHA (jo sabse strong option ho)
   - Encryption: AES
   - Dono passwords strong
   - Allowed hosts / trap host: 192.168.5.67
3. *Administration → Device access*: SNMP sirf **LAN** zone pe tick karo.

### 3. API read-only account
1. *Profiles → Device access → Add*: `Orbit read-only`. Sab **Read-only**.
2. *Authentication → Administrators → Add*: user `orbit-ro`, profile `Orbit read-only`, strong password.
3. *Backup & firmware → API*: **API configuration enable** karo. Allowed IP address: **192.168.5.67**.
4. Orbit official Python SDK (`sophos-firewall-sdk`) se isi user/password ke saath XML API `/webconsole/APIController` use karta hai.

### 4. API control account (phase 4 mein)
- Same tarike se `orbit-rw` banao. Profile mein firewall rules + system ko read-write do.

### 5. Syslog
1. *System services → Log settings → Add* (Syslog server):
   - Name `orbit`
   - IP 192.168.5.67
   - Port 514, UDP
   - Facility `DAEMON`, severity `Information`
   - Format: *Device standard format*
2. Log settings table mein `orbit` column ke liye tick karo: System events, Admin events, VPN, IPS/ATP, Firewall (sirf "denied").

---

## Check (Orbit wala banda karega)
- Zabbix: SNMPv3 host bana ke *Test* dabao. Firewall ki CPU/uptime aani chahiye.
- VM mein syslog check:
  ```
  orbit-compose exec syslog tail -f /var/log/orbit-syslog/fw-$(date +%F).log
  ```
- Test PC se: `Test-NetConnection 192.168.5.67 -Port 10051` → `TcpTestSucceeded : True`
