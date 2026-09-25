# Orbit external probe (cloud VPS)

Kaam: office ki 15 static IPs ko **bahar (internet) se** check karna. Isse pata chalta hai ki lease line sach mein chal rahi hai ya nahi. Office ke andar se "up" dikhna kaafi nahi hai.

## 1. VPS lo
- Koi bhi sasta VPS chalega (about $5/month): 1 vCPU, 1 GB RAM, Ubuntu 24.04.
- India region lo (Mumbai/Bangalore), taaki latency sahi dikhe.

## 2. VPS firewall (sabse zaroori)
- Provider ke firewall/security group mein:
  - **TCP 10051 inbound: sirf office ki 15 static IPs se allow**. Baaki sab block.
  - TCP 22 (SSH): sirf office IPs se.
- VPS ke andar bhi yahi rule lagao:
  ```
  sudo ufw default deny incoming
  sudo ufw allow from <office IP 1> to any port 10051 proto tcp
  # ...har office IP ke liye repeat karo, SSH (22) ke liye bhi
  sudo ufw enable
  ```
- Docker ke published ports UFW ko bypass kar dete hain, isliye **provider-level firewall hi asli protection hai**. Wahan rule zaroor lagao.

## 3. Proxy start karo
```
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2   # ya Docker ka official repo
git clone <orbit repo> && cd orbit/infra/probe      # ya sirf ye folder copy karo
cp .env.example .env && nano .env                   # ORBIT_OFFICE_IPS bharo
mkdir -p enc && openssl rand -hex 32 > enc/orbit-probe.psk && chmod 600 enc/orbit-probe.psk
sudo docker compose up -d
cat enc/orbit-probe.psk                             # ye PSK Zabbix UI mein chahiye
```
- Container `zabbix` user (uid 1997) ke naam se chalta hai. Agar PSK read error aaye:
  `sudo chown 1997 enc/orbit-probe.psk`

## 4. Zabbix mein proxy jodo (Orbit VM wala Zabbix)
1. *Administration → Proxies → Create proxy*
   - Name: `orbit-probe`. Ye `.env` ke `PROBE_NAME` jaisa hi hona chahiye.
   - Mode: **Passive**
   - Interface: VPS ki public IP, port 10051
   - Encryption tab: *Connections to proxy* = PSK. Identity = `orbit-probe-psk`. PSK = file wali value.
2. Zabbix server khud VPS se connect karta hai (Orbit VM → internet → VPS:10051). Office mein koi port kholna nahi padta.
3. Har static IP ke liye ek host banao, jaise `line-<IP>`:
   - *Monitored by proxy*: `orbit-probe`
   - Template: `ICMP Ping`
   - Agar us IP pe koi service khuli hai (jaise VPN 443): `net.tcp.service[tcp,<IP>,443]` item (simple check) bhi daalo.
4. Orbit backend inhi hosts se line ka "outside_ok" padhta hai (API contract: `lines[].static_ip_checks`).

## Check
- Zabbix → *Administration → Proxies*: `orbit-probe` ka "Last seen" 1–2 minute ke andar hona chahiye.
- VPS pe: `sudo docker compose logs -f`
