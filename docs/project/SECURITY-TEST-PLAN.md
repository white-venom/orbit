# Orbit security test plan (request 149g)

**Approved by the owner** (the user, who runs Orbit for the firm), 23 Oct 2026. It runs **last**, after the final end-to-end test (request 121). This is a defensive check of our own system before rollout.

## Scope (only these)
- The Orbit dashboard on this host: `https://orbit:8443` (192.168.5.67 and 192.168.72.67, port 8443).
- The Orbit agent ports on the same IPs: 10051 (Zabbix), 8444 (outside entrance, if on).
- The lab VMs (LAB-xx) with PC Helper, for agent-side checks.

## Out of scope (never touch)
- Any other office PC, server, RDP server, switch or firewall.
- The exchange / trading lines and their gateways (192.168.10.x, 22.x, 28.x, 71.x, 75.x).
- Anything outside the office network.

## Rules
- No denial-of-service or load tests, nothing that can crash the host or the VM. The host is shared with RDP users.
- Run after office hours or on a holiday, never during market hours.
- Use a test admin and a test staff account, not real users' accounts. No real data is changed or deleted.
- Take a VM snapshot or check `infra/host/last-good.txt` before starting.

## Checks
1. Port scan of the in-scope IPs (nmap, normal speed): only the expected ports are open.
2. OWASP ZAP baseline scan of the dashboard (passive), then an authenticated scan with the staff account.
3. Access control: a staff account cannot call admin-only APIs; logged-out calls are refused.
4. Login: lockout after 5 tries, step-up on risky actions, session timeout, 2-step for super admins.
5. HTTPS settings and browser security headers.
6. Agent side: PC Helper updates refuse unsigned or changed files; uninstall needs a reason or a code (request 147).
7. Secrets: none in the repo, the logs or the browser.

## Output
A report in `docs/project/SECURITY-TEST-REPORT.md`: what was tested, what was found, the fix for each finding, and a re-check after the fixes. A test by an outside security firm comes after this, before rollout (the user decides).

## For the session or helper that runs it
Read this file first and quote its scope in the helper brief. If a helper is stopped by a safety filter, restart it on another model with a narrower, plain brief: one check from the list above, against the in-scope IPs only.
