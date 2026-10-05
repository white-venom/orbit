# Orbit Phase 5: n8n alerts, reports and sync (research notes)

Date: 2026-10-05
Status: **partial**. Research was paused when alerts moved to the last phase. Parts marked "(not researched yet — last phase)" still need checking. Anything marked "(unverified)" was not confirmed in an official source.

Context: n8n runs as one more container in the Orbit Docker Compose stack, inside the Ubuntu VM (6 GB RAM, 4 vCPU). Caddy serves sites by host name on port 8443, and `https://n8n.orbit:8443` is reserved. n8n only sends things (alerts, reports, sync). Orbit must keep working if n8n is down. Free options only.

---

## 1. Telegram

### 1.1 Bot setup with BotFather
1. In Telegram, open a chat with **@BotFather**.
2. Send `/newbot`.
3. Enter a **name**. This is the display name, for example "Orbit Alerts".
4. Enter a **username**. It must be 5–32 characters (Latin letters, numbers and underscores only) and end in `bot`, for example `orbit_office_alerts_bot`.
5. BotFather replies with a **token** like `110201543:AAH...`. Anyone with the token controls the bot, so store it only as an n8n credential.
6. Optional: `/setprivacy` (privacy mode). Leave it **on** (the default). Orbit's bot only sends messages and receives button presses.

### 1.2 Group vs direct chat, chat id, privacy mode
- **Group (recommended for alerts):** create a private group such as "Orbit Alerts" with the 2 super admins, then add the bot as a member.
- **Direct chat (for escalation to admin 2):** admin 2 must open the bot and press **Start** once. A bot cannot message a user who has never started a chat with it. (This is a known Bot API rule; not re-checked in this pass.)
- **Getting the chat id:**
  - n8n docs list 3 ways: (a) the Telegram Trigger node; (b) open the group in Telegram Web, where the digits after the letter "g" in the URL are the id; (c) invite `@RawDataBot` to the group, which prints a JSON with a `chat` object.
  - Option (a) uses a webhook, which cannot work on a LAN-only n8n (see 1.6). Without it, call `getUpdates` once after adding the bot and read `chat.id` from the update.
  - Group ids are negative, and n8n needs the leading minus sign. Supergroup ids start with `-100`. A group that is upgraded to a supergroup gets a new id. (The supergroup details are not researched yet — last phase.)
- **Privacy mode (on by default):** the bot sees only commands meant for it, replies to its own messages, and similar. When privacy mode is off, the bot sees every message, and it must be removed and re-added for the change to take effect. Orbit doesn't need privacy mode off.
- Button presses (callback queries) are expected to arrive even with privacy mode on. (unverified; test once)

### 1.3 Message length and formatting
- Text message: **1–4096 characters** after entity parsing.
- Caption on a photo or document: **0–1024 characters**.
- `sendDocument`: up to **50 MB** on the normal Bot API.
- Parse modes: `HTML`, `MarkdownV2`, `Markdown` (legacy).
  - **Use HTML.** It is the default in the n8n Telegram node, and only `<`, `>` and `&` must be escaped.
  - MarkdownV2 needs `_ * [ ] ( ) ~ ` > # + - = | { } . !` escaped, which breaks easily on device names and IPs.
- Inline button `callback_data` is limited to **1–64 bytes**, so use a short value like `ack:12345`.

### 1.4 Rate limits (Telegram Bot FAQ)
- One chat: avoid more than **1 message per second**.
- One group: no more than **20 messages per minute**.
- Broadcast: about **30 messages per second** overall.
- What this means for Orbit: an alert storm (for example a room switch going down and 30 PCs going offline) must be **grouped by Orbit into one message**, not 30.

### 1.5 n8n Telegram node vs plain HTTP Request
- **Telegram node:** the credential needs only the **Access Token**.
  - Operations include Send Message, Edit Message Text, Send Document, Send and Wait for Response, and Callback → Answer Query (text up to 200 characters).
  - Turn **off "Append n8n Attribution"**. It is on by default and adds "This message was sent automatically with n8n".
- **HTTP Request node:** `POST https://api.telegram.org/bot<token>/sendMessage` with a JSON body:
  ```json
  {"chat_id": -1001234567890, "text": "<b>Line DOWN</b> NSE ShareIndia (Airtel)", "parse_mode": "HTML",
   "reply_markup": {"inline_keyboard": [[{"text": "Acknowledge", "callback_data": "ack:12345"}]]}}
  ```
  - `getUpdates` needs the HTTP Request node. (That the Telegram node has no getUpdates operation is unverified.)
  - The token is part of the URL path. The cleanest way to keep it in an n8n credential instead of the workflow JSON is not researched yet — last phase.
- Only outbound HTTPS from the VM to `api.telegram.org:443` is needed. No inbound port is needed.

### 1.6 "Acknowledge" buttons with a LAN-only n8n
- **The Telegram Trigger node cannot work here.**
  - It registers a webhook, and Telegram must reach it from the internet over HTTPS on port 443, 80, 88 or 8443, over IPv4, with TLS 1.2+.
  - The certificate CN or SAN must match the domain. A self-signed certificate is possible only if it is uploaded with `setWebhook`.
  - A LAN-only n8n on `n8n.orbit` fails all of this.
- **The n8n "Send and Wait for Response" / "Approve Within Chat" feature also needs the instance to be reachable from the internet** on the same ports, so it is ruled out too.
- **What works: polling with `getUpdates` from a scheduled workflow.**
  - All traffic is outbound, and the button works from a phone anywhere, even outside the office.
  - Updates are kept on Telegram's servers for up to **24 hours**.
  - Parameters: `offset` (last `update_id` + 1, which also confirms the older updates), `limit` 1–100, `timeout` (long polling), and `allowed_updates` (e.g. `["callback_query"]`).
  - **getUpdates does not work while a webhook is set.** Never activate a Telegram Trigger on this bot, and call `deleteWebhook` once if one was ever set.
  - Run only **one poller per bot**.
  - Flow:
    1. A Schedule Trigger runs every 1 minute.
    2. HTTP `getUpdates` runs with `timeout` ≈ 50 s, so a press is picked up within seconds.
    3. Each `callback_query` (`ack:<alert_id>`, `from.id` = the Telegram user) goes to Orbit's ack API.
    4. `answerCallbackQuery` is called.
    5. `editMessageText` changes the message to "Acknowledged by <name> at 10:42 IST".
  - Store the offset in workflow static data or in Orbit. Static data saves only for published (production) executions, not manual tests.
  - Turn off saving of successful executions for this workflow, or it will create about 1,440 executions per day. (The exact setting name is not researched yet — last phase.)
  - How late `answerCallbackQuery` can be called before it fails is not researched yet — last phase. `editMessageText` is the reliable way to show the result.
- **Alternative: a link to an Orbit ack page** (a URL button or a link in the text).
  - It works only from a device on the office LAN or VPN that can resolve the Orbit host and trusts Orbit's internal CA. A phone outside the office cannot use it.
  - Whether Telegram accepts a URL button pointing to a private IP or a non-public name like `orbit` is unverified. A plain-text link in the message is the fallback.
- **Recommendation:** use the callback button plus the n8n poller as the main ack path, and keep the Orbit dashboard as the second ack path.

---

## 2. WhatsApp (realistic free options for a few alerts a day)

### 2.1 Meta WhatsApp Cloud API (official)
- **Test number:** Meta creates a test business account and test number automatically.
  - It has "relaxed messaging limits" and needs **no payment method** for template messages.
  - It can message only recipient numbers added and verified in the App Dashboard. Third-party guides say **up to 5 recipients** and about 250 messages per 24 h on the test number (unverified on the current Meta page).
  - The quick-start `hello_world` template uses a temporary token that "expires quickly". Real use needs a system-user permanent token.
- **Pricing model (Meta pricing page, checked 2026-10-05):**
  - **Per-message pricing since 1 July 2025.** You are charged only when a **template** message is delivered, at a rate set by the category and the recipient's country.
  - The categories are Marketing, Utility, Authentication and Service.
  - Free: **all non-template (service) messages inside an open customer service window**, **utility templates inside an open window**, and the 72-hour Free Entry Point window from ads (not relevant here).
  - **The customer service window is 24 hours** after the user's last message to the business.
- **Possible change from 1 October 2026 (unverified):** several Meta partners (Vonage, YCloud, Wati, SendPulse, Sinch) report two changes, but Meta's own pricing page did not show this when checked. Treat it as uncertain and check the Meta rate card before deciding.
  - Service messages become billable after **1,000 free service messages per business phone number per month**.
  - Utility templates inside the window are no longer free.
- **India rate:** a utility template costs about **₹0.145 per delivered message** (a third-party figure; unverified). Meta lists India rate changes on 1 Jan 2026 (marketing up) and 1 Apr 2026.
- **What a business-initiated alert needs:**
  - an **approved template** (category Utility), because templates are the only message type allowed outside the 24-hour window
  - **opt-in** from each recipient, which must name the business and the purpose
  - a real business number with a payment method on file (that a payment method is required for a real number is implied by the test-number wording; unverified)
- **Limits:**
  - A new business portfolio can message **250 unique users** outside the window in a moving 24 hours. That is plenty for 2–5 admins.
  - Business verification raises this to 2,000 and more.
  - The pair limit is **1 message every 6 seconds to the same user**.
- **Rough cost:** 10 alerts a day × 2 admins × 30 days = 600 utility templates ≈ ₹87 a month at ₹0.145. It is small, but **not free**, and it needs Meta business setup and a card.
- **A "free" trick (not recommended):** admins message the business number every day to keep the 24-hour window open, so alerts go out as free service messages. It is fragile (the window closes 24 h after their last message), and the October 2026 change above may cap it.

### 2.2 Unofficial libraries: recommend against
- **whatsapp-web.js** (Puppeteer and Chromium, Node 18+). Its README says: "WhatsApp does not allow bots or unofficial clients on their platform, so this shouldn't be considered totally safe."
- **Baileys** says it is not affiliated with WhatsApp and "discourage[s] any stalkerware, bulk or automated messaging usage".
- **WhatsApp Terms of Service** forbid "bulk messaging, auto-messaging, auto-dialing, and the like" and access by "unauthorized or automated means".
- The risk is a **ban on the number used**. For a broking firm, losing a business WhatsApp number is not acceptable.
- **CallMeBot** (free relay): "The Free API is only for personal use". It cannot send to groups or from your own number, and it routes alert text through a third party. Not suitable.

### 2.3 Honest conclusion
- **Now: Telegram plus email.** Both are free and official.
- **WhatsApp later, only if the firm agrees to pay a small amount** through the official Cloud API with Utility templates. Never use the unofficial libraries.

---

## 3. Email (free SMTP)

### 3.1 The firm's own mail or hosting
- Unknown, so make it **settings**: SMTP host, port, TLS mode, user, password and from address.
- Store them in the n8n SMTP credential. Orbit only knows the "to" lists.
- The firm's own domain is the best sender for ISP mails, because it looks official.

### 3.2 Gmail with an app password (free personal account)
- SMTP: `smtp.gmail.com`, port **465 (SSL)** or **587 (TLS/STARTTLS)**. The username is the full address and the password is an **app password**.
- An app password needs **2-Step Verification**. It is a 16-character code made at `myaccount.google.com/apppasswords`.
  - It is **not available** with security-key-only 2SV, Advanced Protection, or work/school accounts.
  - It is **revoked when the Google password changes**.
- "Less secure apps" (plain password) is gone. The Workspace page says it ended on 1 May 2025.
- Sending limits:
  - personal Gmail: **500 emails per day** and up to 500 recipients per message; when the limit is hit, sending is blocked for **1–24 hours**
  - Google Workspace via smtp.gmail.com: 2,000 messages per day
  - Whether SMTP from an app has a lower limit than the web UI on personal accounts is not researched yet — last phase
- Use a **dedicated Gmail account** for Orbit (for example orbit.alerts.<firm>@gmail.com), not a person's mailbox.

### 3.3 Outlook.com personal
- Microsoft ended Basic Authentication for Outlook.com personal accounts on **16 September 2024**.
- The n8n docs say the Send Email (SMTP) node "cannot connect to Outlook.com or Microsoft 365 accounts" and point to the Microsoft Outlook node with OAuth 2.0.
- OAuth on a LAN-only n8n has the same redirect problems as Google (see 6.2). **Not recommended.** (The details of Microsoft's redirect rules are not researched yet — last phase.)

### 3.4 Auto email to the ISP when a lease line is down (design)
- **Settings per line** (in Orbit, edited by admins):
  - line name, gateway IP, ISP (Tata / Airtel), **circuit id**, site address
  - **ISP NOC "to" address(es)**, CC list, firm contact name and phone
  - a switch for auto-send or "ask an admin first"
- **Global:** the from address (an SMTP credential in n8n).
- **Subject:** `[Orbit] DOWN: Airtel circuit <ID>, <line name>, since 10:42 IST <date>`
- **Body:** circuit id, line name, site address, down since (IST), last good check, number of failed checks, contact person and phone, and a request for a ticket number.
- **"Restored" mail:** the same subject with `RESTORED:` in place of `DOWN:`, plus the restore time and the total outage duration.
  - The n8n Send Email node can't set `In-Reply-To` or `References`, so the two mails won't be threaded by headers. The matching subject helps most mail apps (unverified).
- **One outage = one "down" mail + one "restored" mail.**
  - Orbit owns an **outage record**: `outage_id`, line, `started_at`, `down_mail_sent_at`, `restored_at` and `restored_mail_sent_at`.
  - A line counts as DOWN only after N failed checks in a row (for example 3 minutes). It counts as RESTORED only after M good minutes. This stops flapping lines from sending many mails.
  - Orbit sends n8n `line.down` and `line.restored` events that carry `outage_id`. n8n sends each mail once, and Orbit marks the mail as sent when n8n replies.
  - While an outage is open, no new "down" mail goes out for that line.

### 3.5 Network
- The VM must reach the SMTP server outbound (465/587) through the host NAT and firewall 192.168.5.1. Check that the firewall allows it (not checked yet).

---

## 4. n8n in Docker Compose

### 4.1 Image and version
- The image in the official Docker docs is **`n8nio/n8n`**.
- Versions on 2026-10-05 (n8n Docker docs and GitHub releases):
  - **stable 2.41.7** (5 Oct 2026)
  - **beta 2.42.3** (pre-release)
  - the 1.x line still gets maintenance releases (1.123.83 on 30 Sep 2026)
- n8n ships a new minor version most weeks.
- **Pin the exact version** (`n8nio/n8n:2.41.7`) and upgrade on purpose after reading the release notes. Never use `latest`/`stable`/`beta` floating tags in the live stack.
- Docs: "The `stable` version is for production use. `beta` is the most recent release ... may be unstable."

### 4.2 Environment variables (n8n 2.x)
| Variable | Value for Orbit | Note |
|---|---|---|
| `N8N_HOST` | `n8n.orbit` | default `localhost` |
| `N8N_PORT` | `5678` | internal port; Caddy fronts it |
| `N8N_PROTOCOL` | `https` | "protocol used to reach n8n" (Caddy does TLS) |
| `N8N_EDITOR_BASE_URL` | `https://n8n.orbit:8443/` | public editor URL; used in n8n emails |
| `N8N_WEBHOOK_URL` | `https://n8n.orbit:8443/` | **`WEBHOOK_URL` is deprecated from n8n 2.35.0** (still works, logs a warning) |
| `N8N_PROXY_HOPS` | `1` | needed behind one reverse proxy; the proxy must send X-Forwarded-For/Host/Proto |
| `GENERIC_TIMEZONE` and `TZ` | `Asia/Kolkata` | the self-hosted default timezone is America/New_York |
| `N8N_ENCRYPTION_KEY` (or `_FILE`) | random secret | otherwise n8n makes one in `/home/node/.n8n/config`; losing it = losing all credentials |
| `DB_TYPE` + `DB_POSTGRESDB_*` | only if Postgres is chosen (4.3) | defaults: db `n8n`, port 5432, schema `public`, pool size 2; `_FILE` variants exist |
| `N8N_DIAGNOSTICS_ENABLED` | `false` | telemetry off |
| `N8N_VERSION_NOTIFICATIONS_ENABLED` | `false` | no version check calls |
| `N8N_TEMPLATES_ENABLED` | `false` | no template library calls |
| `N8N_DIAGNOSTICS_CONFIG_FRONTEND`, `N8N_DIAGNOSTICS_CONFIG_BACKEND`, `EXTERNAL_FRONTEND_HOOKS_URLS` | empty | from the n8n "isolate n8n" page |
| `N8N_PERSONALIZATION_ENABLED`, `N8N_HIRING_BANNER_ENABLED` | `false` | cosmetic |
| `N8N_BLOCK_ENV_ACCESS_IN_NODE` | `true` | the 2.0 breaking-changes page says the default is now true; the env-var table still says false, so set it explicitly |
| `N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS` | `true` | default true in 2.0 |
| `N8N_SECURE_COOKIE` | leave default `true` | see 4.5 |
| `NODE_OPTIONS` | `--max-old-space-size=768` | cap the heap (see 4.4) |

Other n8n 2.0 changes that matter:
- Task runners are on by default.
- The Execute Command and Local File Trigger nodes are disabled by default.
- MySQL/MariaDB support was dropped.
- The SQLite legacy driver was removed (the new driver uses WAL and a pool of 2).
- File nodes are limited to `~/.n8n-files`.
- **Workflows are now "Published"**, not "Activated". Schedule triggers and production webhooks run only after Publish.
- The CLI `update:workflow` is replaced by `publish:workflow` / `unpublish:workflow`.

Execution data pruning (`EXECUTIONS_DATA_PRUNE`, max age and so on): **not researched yet — last phase**. It matters because the Telegram poller runs every minute.

### 4.3 Database: reuse Orbit's Postgres 16 or SQLite
- **n8n's Postgres support policy:** "the latest two actively maintained PostgreSQL major versions (17 and 18, as of July 2026)" plus **one more for compatibility (16)**. The range "shifts each year".
  - So **Postgres 16 works now, but it is the oldest supported version and may drop out of n8n's supported list in a coming yearly shift.**
- **If Postgres is chosen:** give n8n its own database and user:
  ```sql
  CREATE USER n8n WITH PASSWORD '<random>';
  CREATE DATABASE n8n OWNER n8n;
  ```
  - n8n's docs use `GRANT ALL PRIVILEGES ON DATABASE`. On Postgres 15+, making the user the **database owner** is what lets it create tables in `public` (from the PostgreSQL 15 change to public-schema rights; not re-checked in this pass).
- **SQLite:** this is the default. The file sits in the `n8n_data` volume (`/home/node/.n8n/database.sqlite`). The 2.0 driver uses WAL and pooling.
- **Recommendation: SQLite for Orbit.**
  - n8n's load, upgrades and execution history never touch Orbit's database, which fits "Orbit must keep working if n8n is down".
  - It avoids the Postgres 16 support-window issue.
  - Volume is tiny (a few alerts, one poller and a few reports).
  - The nightly VM backup already covers the volume.
  - Move to its own Postgres database only if volume grows.

### 4.4 RAM for a small instance
- n8n's memory docs give no self-hosted minimum.
- Memory grows with JSON and binary data size, the number of nodes, **Code nodes**, **manual executions** (data is copied for the editor) and parallel workflows.
- n8n's embed prerequisites page is reported to show 320 MB–2 GB as an illustrative range and about 100 MB idle on n8n Cloud (third-party summary; unverified, the page has moved).
- **Plan:**
  - n8n main: limit **1 GB** (`mem_limit`) with heap 768 MB
  - external runner: limit **512 MB**
  - These are estimates (unverified). Check `docker stats` on orbit-test.
- Before adding it to the live 6 GB VM, check free RAM.

### 4.5 Behind Caddy on its own host name; secure cookies with the internal CA
- Caddy site block (sketch):
  ```
  n8n.orbit:8443 {
      tls internal
      reverse_proxy n8n:5678
  }
  ```
  - `.orbit` is not one of Caddy's automatic "local" TLDs (localhost, .local, .internal, .home.arpa), so set **`tls internal` explicitly**. Otherwise Caddy tries a public certificate and fails.
  - Caddy's local CA root lives in its data dir under `pki/authorities/local`. The root never expires, and intermediates renew automatically.
- That Caddy's `reverse_proxy` sends X-Forwarded-For/Proto/Host by default and handles websockets is from Caddy's reverse_proxy docs; not re-checked in this pass.
- **Secure cookies:** `N8N_SECURE_COOKIE=true` (the default) works because the browser reaches n8n over HTTPS through Caddy. Do not turn it off.
  - Admin PCs must trust Caddy's root CA (as they already do for `https://orbit:8443`).
  - Admin PCs need a hosts entry `n8n.orbit` → host IP. The Orbit installer writes only `orbit`, so add it by hand on the 1–2 admin PCs that edit workflows.
- **n8n calling Orbit over HTTPS through Caddy** would need the CA. n8n docs: mount the CA certs to `/opt/custom-certificates` and `chown -R 1000:1000`.
  - Simpler: n8n calls Orbit over the **internal Docker network** (`http://<orbit-backend>:<port>`), so no CA is needed.
- **Suggestion:**
  - Do not publish the n8n port on the host.
  - Have Caddy refuse `/webhook*` and `/webhook-test*` from the LAN. Only Orbit and Zabbix (same Compose network) call webhooks.
  - Optionally limit the editor to admin IPs. (The Caddy matcher syntax is not researched yet — last phase.)

### 4.6 Owner account (user management)
- **Basic auth and JWT auth were removed in n8n 1.0.** `N8N_USER_MANAGEMENT_DISABLED` no longer exists.
- On the first visit to the editor, you create the **owner account** (password at least 8 characters, with a number and a capital letter).
- SMTP for invites is optional; invite links can be copied by hand. Without SMTP, users can't reset their own passwords.
- Reset if locked out: `n8n user-management:reset`.
- Plan: create the owner right after the first start, before anyone else can reach the page.
- `N8N_MFA_ENFORCED_ENABLED` exists. MFA availability in the free edition and the role list are not researched yet — last phase.

### 4.7 Task runners
- From 2.0, **all Code node executions run on task runners**. `N8N_RUNNERS_ENABLED` is deprecated (always on).
- **Internal mode** (the runner as a child process in the n8n container) is **deprecated** and "isn't recommended for production". The docs say to use it only on isolated instances without sensitive data.
- **External mode** (recommended): a sidecar container `n8nio/runners:<same version>`.
  - The versions **must match** n8n.
  - Main container: `N8N_RUNNERS_MODE=external`, `N8N_RUNNERS_BROKER_LISTEN_ADDRESS=0.0.0.0`, `N8N_RUNNERS_AUTH_TOKEN=<secret>`.
  - Runner: `N8N_RUNNERS_TASK_BROKER_URI=http://n8n:5679` and the same token.
- **Built-in modules:** the runner image's `/etc/n8n-task-runners.json` already sets `NODE_FUNCTION_ALLOW_BUILTIN: "crypto"` and `NODE_FUNCTION_ALLOW_EXTERNAL: "moment"` for the JS runner.
  - In external mode, set these on the **runner container**, or mount your own JSON.
  - In internal mode, set `NODE_FUNCTION_ALLOW_BUILTIN=crypto` on the n8n container.
- If Orbit avoids Code nodes (see 5.2), the runner is still started but barely used.

### 4.8 Backups (CLI)
- Run inside the container: `docker exec -u node -it n8n <command>`.
  - `n8n export:workflow --backup --output=/home/node/.n8n/backups/workflows/`
  - `n8n export:credentials --backup --output=/home/node/.n8n/backups/credentials/` (stays **encrypted** with the encryption key)
  - `--decrypted` writes every secret in clear text. Don't use it except for a one-time move into a protected place.
  - Restore: `n8n import:workflow --separate --input=...` and `n8n import:credentials --separate --input=...`
  - There is also `n8n export:entities --outputDir=...` / `import:entities` for a whole-database move.
- **CLI backups do NOT include:** users and roles, execution history, variables, or instance settings including the **encryption key**.
  - Also back up the `n8n_data` volume (the `config` file holds the key, and with SQLite the database too) and keep the key in Orbit's secret store.
- Restore order: stop n8n → restore `.n8n` → restore the database if Postgres → restore env/config → start.
- Suggestion: a nightly export job, plus the export JSON of workflows (no secrets) committed to the Orbit repo so the flows are reviewable.

---

## 5. Webhook signing

### 5.1 Orbit side (Python)
- Pattern: HMAC-SHA256 over `timestamp + "." + payload`, with a **5-minute window**. This is the same pattern Stripe documents (default tolerance 5 minutes, constant-time compare, never a tolerance of 0).
- Python: `hmac.new(key, msg, hashlib.sha256)` and `hmac.compare_digest()` for constant-time comparison.
- **Problem:** n8n's Webhook node parses JSON, and re-serializing it in n8n won't give the same bytes. **Fix: sign a string field** that survives parsing unchanged:
  ```python
  import hmac, hashlib, json, time, uuid
  event = {"id": str(uuid.uuid4()), "type": "line.down", "outage_id": 812, "line": "NSE ShareIndia Airtel", ...}
  event_str = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
  ts = str(int(time.time()))
  sig = hmac.new(SECRET, f"{ts}.{event_str}".encode("utf-8"), hashlib.sha256).hexdigest()
  body = {"event": event_str}                       # n8n reads $json.body.event as the exact string
  headers = {"X-Orbit-Timestamp": ts, "X-Orbit-Signature": "v1=" + sig, "X-Orbit-Key": HEADER_KEY}
  ```
- Each event carries an `id`, and Orbit retries with the same id, so n8n or Orbit can drop duplicates.
- Orbit keeps an **outbox table** and retries with backoff if n8n is down, so no alert is lost.
- Orbit sends to `http://n8n:5678/webhook/<path>` over the internal Docker network.
- Use separate secrets for Orbit→n8n and n8n→Orbit.

### 5.2 n8n side
- **Webhook node "Header Auth"** (built in; also Basic auth and JWT auth) checks one static header value against a credential.
  - It's a good **first gate** (`X-Orbit-Key`), but it gives no integrity and no replay protection.
  - JWT auth with a short `exp` could give a replay window natively, but whether n8n enforces `exp` is unverified.
- **HMAC check without any Code node (recommended):**
  1. **Crypto node**, action **Hmac**, type SHA256, encoding HEX, value `{{ $json.headers["x-orbit-timestamp"] }}.{{ $json.body.event }}`. The secret comes from a **Crypto credential ("Hmac Secret")**, so it is stored encrypted and not in the workflow JSON.
  2. **IF node:** the computed value equals the header without `v1=`, **and** `abs(now - timestamp) <= 300`.
  3. On false, a Respond to Webhook node returns 401 and the workflow stops.
  - The IF compare is not constant-time. That is acceptable on an internal Docker network.
- **Code node option:** `require('crypto')` works on external runners by default (see 4.7). In internal mode, it needs `NODE_FUNCTION_ALLOW_BUILTIN=crypto`.
  - Env access from Code nodes is blocked by default in 2.0, so the secret would have to sit in the workflow code. That is worse than the Crypto credential.
- The Webhook node also has a **Raw Body** option and an **IP allowlist** option. Docker IPs can change, so the allowlist is weak here.
- Max payload is 16 MiB by default (`N8N_PAYLOAD_SIZE_MAX`).

### 5.3 Zabbix 7.0 webhook media type
- The script is JavaScript (Duktape) and runs **on the Zabbix server** (alerter processes).
  - It gets the media type parameters as a JSON `value`, and must `return`.
  - The timeout is 1–60 s (default 30 s).
  - User macros are allowed in parameters.
- **Custom headers:** `var req = new HttpRequest(); req.addHeader('X-Orbit-Timestamp: ' + ts);` then `req.post(url, body)` and `req.getStatus()`.
  - There is a limit of 10 HttpRequest objects per script.
  - **No TLS or CA options are documented** for HttpRequest, so call n8n (or Orbit) over the internal Docker network over plain HTTP.
- **HMAC:** the 7.0 "Additional JavaScript objects" page documents `hmac('<hash type>', key, data)`, which "returns a HMAC hash as a hex-formatted string; md5 and sha256 are supported". There are also `sha256()`, `md5()`, `btoa()`, `atob()` (7.0.1+) and `sign()` (RSA-SHA256).
  - It was added in 6.2 (ZBXNEXT-7615).
  - The page doesn't say in words that it applies to webhook scripts as well as preprocessing. Webhooks use the same server-side engine, but **test it once on orbit-test** (unverified).
  - Getting the time in seconds: `Math.floor(Date.now()/1000)`.
  - Keeping the secret in a secret user macro used as a webhook parameter is unverified.
- **Recommendation:**
  - Send Zabbix problems **to Orbit**, not straight to n8n, either with this webhook or by Orbit reading Zabbix problems as it does now.
  - Orbit then holds the alert, the ack state and the escalation, and is the **only** sender of events to n8n.
  - Keep Zabbix→n8n direct only as a fallback.

---

## 6. Google Sheets inventory sync (free Google account)

### 6.1 Service account (recommended)
1. In Google Cloud Console (free, no billing needed for the Sheets API), create a project.
2. Enable the **Google Sheets API** and the **Google Drive API**. n8n says Sheets needs Drive too.
3. In APIs & Services → Credentials, create a **service account**. Under Keys, add a JSON key.
4. In n8n, create a "Google Service Account" credential: Service Account Email = `client_email`, Private Key = `private_key`. Do not enable "Impersonate a User" (that needs Workspace domain-wide delegation).
5. **Create the spreadsheet in the firm's own Google account, then Share it with the service account email as Editor.**
- **Important (n8n docs):** service accounts created after **15 April 2025 have no Drive storage and cannot own files**, so they can't create a new spreadsheet. They can only edit files shared with them, or work in Shared Drives.
- There is no OAuth screen and no token expiry problem. The refresh-token limits "do not apply to service accounts".

### 6.2 OAuth2: can a LAN-only n8n finish it?
- The redirect happens in the admin's browser, so n8n need not be reachable from the internet. n8n docs: a local instance needs "no public domain, SSL certificate, or port forwarding" and Google accepts `http://localhost:5678/rest/oauth2-credential/callback`.
- **But Google's redirect URI rules block `https://n8n.orbit:8443/...`:**
  - HTTPS is required except for localhost.
  - **Raw IPs are not allowed** except localhost.
  - **The host TLD must be on the public suffix list**, and `.orbit` is not.
  - So it would only work by opening the editor as `http://localhost:5678` (for example through an SSH tunnel to the VM) while connecting.
- **Apps in "Testing" status with External users get refresh tokens that expire in 7 days**, so the connection must be redone weekly unless the app is published.
- Publishing with the Sheets scope may need Google verification. The details are not researched yet — last phase.
- Verdict: **don't use OAuth2 here.**

### 6.3 Quotas (Sheets API)
- Read: **300 per minute per project** and **60 per minute per user per project**. Write: the same.
- **No daily limit** as long as the per-minute limits are kept.
- 2 MB payload recommended; 180 s timeout.
- Going over gives **429**; retry with exponential backoff.
- The limits page also says charges may apply for going over quotas from 2026 (unverified details).
- Orbit's size (about 170 devices) fits in one or a few batch writes per run.

### 6.4 Recommendation
- **Service account plus one shared sheet.**
- A nightly n8n Schedule (for example 02:00 IST) calls an Orbit inventory export API, then writes the whole table in one batch, keyed by `device_key`.
- How the n8n Google Sheets node batches "append or update" (one API call per row or not) is not researched yet — last phase. If it is per row, use "clear + append" or the HTTP Request node with `values:batchUpdate` through the same credential.

---

## 7. Escalation and reports

### 7.1 Escalation to admin 2 (no paid features)
- **Orbit keeps the alert state:**
  - an `alerts` table with: id, source, severity, status (open/acked/closed), `created_at`, `acked_by`, `acked_at`, `acked_via` (dashboard/telegram), `escalation_level`, `next_escalation_at`
  - an **ack API**, used by the n8n poller and the dashboard button
  - an **ack page** in the dashboard for LAN users
- **n8n only sends.** Two ways to trigger the escalation:
  1. **Orbit's own timer (preferred):**
     - When `next_escalation_at` passes and the alert is still open, Orbit sends an `alert.escalate` event.
     - n8n sends it to admin 2 by Telegram DM plus email.
     - All the logic and state stay in Orbit and survive an n8n restart.
  2. **A scheduled scan in n8n:**
     - Every 1–2 minutes, n8n calls `GET /api/alerts/due-escalations` (signed), sends, then calls `POST /api/alerts/{id}/escalated`.
     - It works, but the "when" logic is split between two places.
- **Wait node (not recommended for this):**
  - It can resume after a time interval, at a time, or on a webhook call (`$execution.resumeUrl`).
  - Waits over 65 s are stored in the database and survive restarts.
  - But each open alert becomes a parked execution, the ack state is hidden inside n8n, the wait uses server time regardless of timezone, and the "resume URL" is LAN-only.
- Market-hours rules (for example escalate faster during 09:15–15:30 IST): Orbit already has a market-hours module, so keep that logic in Orbit.

### 7.2 Daily and monthly reports with the Schedule Trigger (IST)
- Timezone order: the **workflow timezone** setting if set, otherwise the instance timezone (`GENERIC_TIMEZONE`). The self-hosted default is America/New_York, so **set `GENERIC_TIMEZONE=Asia/Kolkata` and `TZ=Asia/Kolkata`**, and set each workflow's timezone too.
- Interval options: seconds, minutes, hours, days, weeks, **months (day of month 1–31, hour, minute)** and custom cron (6 fields with optional seconds, e.g. `0 9 * * 1-5`).
- **The workflow must be Published** for the schedule to run. Variables in cron expressions are read only at publish time.
- Daily report: 09:00 IST, Monday to Friday (or every day). n8n calls an Orbit summary API → Telegram message + email.

### 7.3 Monthly lease-line uptime report
- Schedule: Months, day 1, 07:00 IST.
- **HTTP Request** `GET http://<orbit>/api/reports/lease-lines?month=2026-09&format=xlsx` (signed). Set Response Format **File** so the output lands in a binary field.
- **Send Email** node: attach the binary property (comma-separated list for several files). Add a Telegram `sendDocument` (≤ 50 MB) if wanted.
- **Who builds the file: Orbit.** Orbit already has a reports module, and the same file can then be downloaded from the dashboard.
  - n8n's Convert to File node can make CSV/XLS/**XLSX**/ODS/HTML/JSON/RTF from JSON items, but it has **no PDF output**. A PDF must come from Orbit.
- The content and SLA math of the report (uptime % per line during market hours vs 24×7, outage list with ticket numbers) is not researched yet — last phase.

---

## Recommendations for Orbit

1. **Channels now: Telegram (main) + email (second).**
   - WhatsApp only later, only if the firm pays a small monthly amount, and only through the official Cloud API with Utility templates.
   - Never use whatsapp-web.js, Baileys or relays.
2. **Orbit owns all alert state:**
   - alerts, acks, escalation timers and line outages (one `outage_id` = one down mail + one restored mail)
   - an **outbox table** with retries, so nothing is lost while n8n is down
   - an "Alerts engine: down" tile on the dashboard from `GET http://n8n:5678/healthz`
3. **Route Zabbix problems through Orbit**, not straight to n8n. Orbit is the single, signed source of events.
4. **Add n8n to Compose:**
   - pinned `n8nio/n8n:2.41.7` plus `n8nio/runners:2.41.7` (external mode, same version)
   - **SQLite** in its own volume
   - `Asia/Kolkata`, telemetry, version checks and templates off
   - `N8N_WEBHOOK_URL` (not `WEBHOOK_URL`), `N8N_PROXY_HOPS=1`
   - encryption key from a secret file
   - memory limits of about 1 GB + 512 MB; check free RAM on the VM first
5. **Caddy:**
   - `n8n.orbit:8443` with `tls internal`
   - no host port for n8n
   - block `/webhook*` from the LAN
   - a hosts entry for `n8n.orbit` on the admin PCs only
   - create the owner account right after the first start
6. **Signing:** use `v1` HMAC-SHA256 over `timestamp.event_string`, with a 300 s window, event-id dedupe and a Header Auth first gate. In n8n, verify with the **Crypto node + Crypto credential + IF node** (no secret in code).
7. **Telegram:**
   - one private alert group plus a DM to admin 2
   - HTML formatting, attribution off, Orbit groups alert storms into one message
   - ack via **callback buttons + a getUpdates poller** (Schedule every minute, long poll about 50 s)
   - never a Telegram Trigger on this bot
8. **Email:**
   - the firm's own SMTP if it exists; otherwise a dedicated Gmail with 2SV and an app password (500 mails a day)
   - ISP NOC addresses and circuit ids are per-line settings, with an "ask an admin first" switch
9. **Reports:** Orbit builds the XLSX (and PDF). n8n Schedules in IST fetch the file and mail it: daily at 09:00 and monthly on the 1st at 07:00.
10. **Google Sheets:** use a service account. The sheet is owned by the firm's account and shared with the service account email. One nightly batch write keyed by `device_key`.
11. **Backups:**
    - nightly `export:workflow --backup` and `export:credentials --backup` (encrypted)
    - plus the `n8n_data` volume and the encryption key
    - workflow JSON (no secrets) kept in the repo
12. **Before building (last phase):**
    - re-check the n8n version and Postgres/SQLite notes
    - confirm outbound 443 to `api.telegram.org` and 465/587 to SMTP through 192.168.5.1
    - test `hmac()` in a Zabbix webhook, the callback buttons in a group, and the items marked "not researched yet" above

---

## Sources

Telegram
- Bot FAQ (rate limits, webhook vs polling): https://core.telegram.org/bots/faq
- Bot features (BotFather, privacy mode, inline keyboards): https://core.telegram.org/bots/features
- Bot API reference (sendMessage, getUpdates, InlineKeyboardButton, limits): https://core.telegram.org/bots/api
- Webhook guide (ports, TLS, certificates): https://core.telegram.org/bots/webhooks
- n8n Telegram credential: https://docs.n8n.io/integrations/builtin/credentials/telegram/
- n8n Telegram node common issues (chat id, rate limit, attribution): https://docs.n8n.io/integrations/builtin/app-nodes/n8n-nodes-base.telegram/common-issues/
- n8n Telegram message operations (Send and Wait, Approve Within Chat): https://docs.n8n.io/integrations/builtin/app-nodes/n8n-nodes-base.telegram/message-operations/
- n8n Telegram callback operations: https://docs.n8n.io/integrations/builtin/app-nodes/n8n-nodes-base.telegram/callback-operations/
- n8n Telegram Trigger common issues: https://docs.n8n.io/integrations/builtin/trigger-nodes/n8n-nodes-base.telegramtrigger/common-issues/

WhatsApp
- Meta pricing: https://developers.facebook.com/docs/whatsapp/pricing and https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing
- Meta pricing updates: https://developers.facebook.com/docs/whatsapp/pricing/updates-to-pricing
- Meta platform overview (test accounts, templates, pair limit): https://developers.facebook.com/documentation/business-messaging/whatsapp/about-the-platform
- Meta messaging limits: https://developers.facebook.com/documentation/business-messaging/whatsapp/messaging-limits
- Meta Cloud API get started: https://developers.facebook.com/docs/whatsapp/cloud-api/get-started/
- Partner reports of the October 2026 change (unverified): https://www.ycloud.com/blog/whatsapp-api-message-pricing-update-effective-october-1-2026 ; https://api.support.vonage.com/hc/en-us/articles/29982160922268 ; https://www.wati.io/en/blog/whatsapp-service-message-pricing/
- India utility rate figure (third party, unverified): https://m.aisensy.com/blog/whatsapp-pricing-update-october-2026/
- whatsapp-web.js: https://github.com/pedroslopez/whatsapp-web.js
- Baileys: https://github.com/WhiskeySockets/Baileys
- WhatsApp Terms of Service: https://www.whatsapp.com/legal/terms-of-service
- CallMeBot: https://www.callmebot.com/blog/free-api-whatsapp-messages/

Email
- Gmail sending limits: https://support.google.com/mail/answer/22839
- Google app passwords: https://support.google.com/accounts/answer/185833
- Gmail SMTP server option (Workspace page): https://knowledge.workspace.google.com/admin/gmail/send-email-from-a-printer-scanner-or-app
- Outlook.com basic auth end (Microsoft support article): https://support.microsoft.com/en-us/office/outlook-com-no-longer-supports-auth-plain-authentication-07f7d5e9-1697-465f-84d2-4513d4ff0145
- n8n Outlook SMTP note: https://docs.n8n.io/integrations/builtin/credentials/send-email/outlook/
- n8n Send Email node: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.sendemail.md

n8n hosting
- Docker install: https://docs.n8n.io/deploy/host-n8n/install-options/install-with-docker.md
- Docker Compose install: https://docs.n8n.io/deploy/host-n8n/install-options/install-using-docker-compose.md
- Releases: https://github.com/n8n-io/n8n/releases
- 2.0 breaking changes: https://docs.n8n.io/changelog/v20-breaking-changes.md
- Choosing the database: https://docs.n8n.io/deploy/host-n8n/configure-n8n/choose-n8ns-database.md
- Env vars, database: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/database.md
- Env vars, deployment: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/deployment.md
- Env vars, security: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/security.md
- Env vars, endpoints: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/endpoints.md
- Env vars, task runners: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/task-runners.md
- Task runner setup: https://docs.n8n.io/deploy/host-n8n/configure-n8n/set-up-task-runners.md
- Runner image config: https://raw.githubusercontent.com/n8n-io/n8n/master/docker/images/runners/n8n-task-runners.json
- Enable modules in the Code node: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/enable-modules-in-code-node.md
- Reverse proxy and webhook URL: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/configure-webhook-urls-with-reverse-proxy.md
- Custom CA: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/configure-custom-ssl-certificate-authorities.md
- Encryption key: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/set-a-custom-encryption-key.md
- Telemetry: https://docs.n8n.io/deploy/host-n8n/configure-n8n/security/control-telemetry.md
- Isolate n8n: https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/isolate-n8n.md
- User management: https://docs.n8n.io/deploy/host-n8n/configure-n8n/user-management.md
- CLI: https://docs.n8n.io/deploy/host-n8n/configure-n8n/use-the-command-line.md
- Backup and restore: https://docs.n8n.io/deploy/host-n8n/keep-n8n-running/backup-and-restore.md
- Memory issues: https://docs.n8n.io/deploy/host-n8n/configure-n8n/scaling/fix-memory-issues.md
- Caddy automatic HTTPS and local CA: https://caddyserver.com/docs/automatic-https

n8n nodes
- Webhook: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook.md
- Crypto: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.crypto/
- Code: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.code.md
- Wait: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.wait.md
- Schedule Trigger: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.scheduletrigger.md
- HTTP Request: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest.md
- Convert to File: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.converttofile/
- Workflow static data: https://docs.n8n.io/build/code-in-n8n/cookbook/built-in-methods-and-variables-examples/getworkflowstaticdata.md

Signing
- Python hmac: https://docs.python.org/3/library/hmac.html
- Stripe signature pattern (timestamp + body, 5-minute tolerance): https://docs.stripe.com/webhooks#verify-manually
- Zabbix 7.0 additional JavaScript objects (HttpRequest, hmac): https://www.zabbix.com/documentation/7.0/en/manual/config/items/preprocessing/javascript/javascript_objects
- Zabbix 7.0 webhook media type: https://www.zabbix.com/documentation/7.0/en/manual/config/notifications/media/webhook
- Zabbix webhook examples: https://www.zabbix.com/documentation/7.0/en/manual/config/notifications/media/webhook/webhook_examples
- Zabbix 6.2 release notes (hmac added, ZBXNEXT-7615): https://www.zabbix.com/rn/rn6.2.0alpha2

Google
- Sheets API limits: https://developers.google.com/workspace/sheets/api/limits
- OAuth 2.0 web server flow (redirect URI rules): https://developers.google.com/identity/protocols/oauth2/web-server
- OAuth 2.0 overview (7-day Testing tokens, service accounts): https://developers.google.com/identity/protocols/oauth2
- n8n Google service account credential: https://docs.n8n.io/integrations/builtin/credentials/google/service-account/
- n8n Google OAuth credential: https://docs.n8n.io/integrations/builtin/credentials/google/oauth-single-service/
- Service accounts and Drive storage after 15 April 2025 (third-party confirmation): https://fivetran.com/docs/activations/destinations/available-destinations/google-drive/troubleshooting/service-accounts-storage-quota
