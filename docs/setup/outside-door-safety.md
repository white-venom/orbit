# Orbit outside door: safety sheet (for the firewall team)

Orbit is the office's own IT dashboard (it runs on the server 192.168.5.67). PCs outside the office (branches, home)
need to send it their monitoring data and get updates and remote help. This sheet explains the one port we ask for.

## What we ask for
**One TCP port on one public IP, to one server.** Nothing else.

| Public side | Forwarded to | Protocol |
|---|---|---|
| `115.241.72.138:8443` | `192.168.5.67:8444` | TCP |

No 10051, no RDP (3389), no SSH, no "all ports". Never forward to `192.168.5.67:8443` (that is the office dashboard).

**Delete any old public 10051 forward.** An earlier design forwarded a public port 10051 (Zabbix) to this server. If
such a port-forward or policy exists on any firewall, delete it now: the server's Windows Firewall is off, so nothing
on the server closes it. After the change, the outside test below must show that 10051 is closed.

## What answers there
A small guard program on the Orbit server takes the port, then Orbit's web server (Caddy) answers **only Orbit's own
PC programs**:

- **Without an Orbit PC certificate** (anyone on the internet): a health check (`{"status":"ok"}`), Orbit Setup's
  installer download and enrollment, and the request for a PC certificate. **Through this port the installer download
  and the enrollment always need a valid install code from IT**, even if the office's "ask for an install code" switch
  is off (that switch only applies on the office LAN). The certificate request needs the PC's own Orbit identity plus
  an earlier enrollment with an install code. The PC then waits on Orbit's Pending list until IT approves it.
  Everything else is refused (403).
- **With a PC certificate**: one encrypted tunnel for that PC's Orbit programs (monitoring, updates, remote help),
  exactly what the PC does in the office. Orbit signs one certificate per PC; its key is made on the PC and can't be
  exported from it.
- A certificate Orbit did not sign, an expired one, or another server name: **refused in the TLS handshake**. A revoked
  certificate: refused at once, and its open connections are cut.

## What can't happen through it
- **No dashboard**: no dashboard page, no sign-in, no dashboard API. The MeshCentral and Zabbix web pages are not there
  either. These are not served on this port at all (the scan below proves it).
- **No access to the office network**: the port leads only into Orbit's own software (inside its virtual machine),
  never to other servers, file shares, SSH or RDP.
- **Office PCs are not affected**: they keep using Orbit on the LAN as today.

## Protection, layer by layer
1. One port, one IP, one server.
2. **A certificate per PC (mutual TLS)**, checked before any request is read. IT can **Revoke** a PC on the dashboard
   (lost or stolen laptop, someone leaving): it is cut off at once and gets no new certificate until a super admin
   allows it. Retired or deleted PCs, and PCs whose Orbit identity changed, are cut off automatically.
3. **Limits**: connections per address and in total are capped. **20 refused attempts in 10 minutes block the address
   for 15 minutes**, then 1 hour, 6 hours, 1 day and 7 days if it continues. A blocked address is dropped before TLS.
   The branches' fixed IPs can go on a "never block" list.
4. **Logs and alerts**: every request and every failed handshake is logged with its source address. Orbit's Alerts
   tab shows a daily summary of refused attempts, each blocked address, and any revoked PC that tries again (critical).
   The Firewalls page shows the counts, the blocked addresses and an Unblock button.
5. TLS 1.2 or newer; the server's certificate is Orbit's own, and the PCs check it.

## What you can add on your side (recommended)
- Allow only the branches' fixed public IPs as the source (or at least India only).
- Your intrusion prevention (IPS) on the rule, and "log all sessions".

## How to close it again
- **On the firewall**: delete the port-forward or disable the policy. PCs outside go offline in Orbit; office PCs are
  untouched.
- **On the Orbit server** (IT, no admin, no restart): `infra\host\Invoke-OrbitVMControl.ps1 -Action door-off` closes
  port 8444 at once. `-Action door-on -Name orbit-test -PortSet Main` opens it again.

## Proof
- **From outside** (a PC on home broadband or a phone hotspot, never inside the office):
  `powershell -ExecutionPolicy Bypass -File infra\tools\Test-OrbitDoorFromOutside.ps1 -PublicAddress 115.241.72.138`
  shows that only port 8443 answers, that nothing useful answers without an Orbit certificate (no dashboard,
  MeshCentral or Zabbix page), and that a self-made certificate is refused. Each line says PASS or FAIL.
- **On the Orbit server** (also after every restart): `infra\host\Test-OrbitDoor.ps1`.

## The port-forward
**FortiGate (CLI)**: replace `<WAN port>` and `<LAN port>` (the port facing 192.168.5.x); `srcaddr` can be an address
group of the branches' public IPs instead of `all`.
```
config firewall vip
    edit "orbit-door"
        set extintf "<WAN port>"
        set extip 115.241.72.138
        set mappedip "192.168.5.67"
        set portforward enable
        set extport 8443
        set mappedport 8444
    next
end
config firewall service custom
    edit "orbit-door"
        set tcp-portrange 8444
    next
end
config firewall policy
    edit 0
        set name "orbit-door"
        set srcintf "<WAN port>"
        set dstintf "<LAN port>"
        set srcaddr "all"
        set dstaddr "orbit-door"
        set service "orbit-door"
        set schedule "always"
        set action accept
        set nat disable
        set logtraffic all
    next
end
```
FortiOS checks the service after the translation, so the service is the mapped port 8444. With an IPS licence, add
`set utm-status enable` and `set ips-sensor "default"` to the policy.

**Sophos**: a DNAT rule (Rules and policies > NAT rules) `115.241.72.138:8443` -> `192.168.5.67:8444` (TCP), and a
firewall rule allowing the WAN zone to reach 192.168.5.67 on TCP 8444, with IPS and logging on.

Questions: Orbit's IT team. Technical details: `docs/setup/outside-networks.md`.
