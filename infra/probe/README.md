# Orbit external probe (cloud VPS), OPTIONAL FALLBACK

> **Not part of the current plan (2026-09-25).** The outside check of the 15 static IPs is done by one branch PC that has its own broadband and runs the Orbit agent's outside-checker collector. There's no cloud server. Use this folder only if no branch PC can do it.

Purpose: check the office's 15 static IPs **from outside (the internet)**. This shows whether a lease line really works. Showing "up" from inside the office is not enough.

## 1. Get a VPS
- Any cheap VPS will do (about $5/month): 1 vCPU, 1 GB RAM, Ubuntu 24.04.
- Choose an India region (Mumbai/Bangalore), so the latency is realistic.

## 2. VPS firewall (most important)
- In the provider's firewall/security group:
  - **TCP 10051 inbound: allow only from the office's 15 static IPs**. Block everything else.
  - TCP 22 (SSH): only from the office IPs.
- Add the same rules inside the VPS too:
  ```
  sudo ufw default deny incoming
  sudo ufw allow from <office IP 1> to any port 10051 proto tcp
  # ...repeat for each office IP, and also for SSH (22)
  sudo ufw enable
  ```
- Docker's published ports bypass UFW, so **the provider-level firewall is the real protection**. Always add the rule there.

## 3. Start the proxy
```
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2   # or Docker's official repo
git clone <orbit repo> && cd orbit/infra/probe      # or copy only this folder
cp .env.example .env && nano .env                   # fill in ORBIT_OFFICE_IPS
mkdir -p enc && openssl rand -hex 32 > enc/orbit-probe.psk && chmod 600 enc/orbit-probe.psk
sudo docker compose up -d
cat enc/orbit-probe.psk                             # this PSK is needed in the Zabbix UI
```
- The container runs as the `zabbix` user (uid 1997). If you get a PSK read error:
  `sudo chown 1997 enc/orbit-probe.psk`

## 4. Add the proxy in Zabbix (the Zabbix on the Orbit VM)
1. *Administration → Proxies → Create proxy*
   - Name: `orbit-probe`. It must match `PROBE_NAME` in `.env`.
   - Mode: **Passive**
   - Interface: the VPS public IP, port 10051
   - Encryption tab: *Connections to proxy* = PSK. Identity = `orbit-probe-psk`. PSK = the value from the file.
2. The Zabbix server connects to the VPS by itself (Orbit VM → internet → VPS:10051). No port needs to be opened at the office.
3. Create one host for each static IP, for example `line-<IP>`:
   - *Monitored by proxy*: `orbit-probe`
   - Template: `ICMP Ping`
   - If a service is open on that IP (for example VPN 443), also add a `net.tcp.service[tcp,<IP>,443]` item (simple check).
4. The Orbit backend reads each line's "outside_ok" from these hosts (API contract: `lines[].static_ip_checks`).

## Check
- Zabbix → *Administration → Proxies*: the "Last seen" of `orbit-probe` should be within 1–2 minutes.
- On the VPS: `sudo docker compose logs -f`
