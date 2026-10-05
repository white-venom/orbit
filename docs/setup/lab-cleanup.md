# Clean up the lab test data

`infra/host/Clear-OrbitLabData.ps1` removes the Orbit TEST data (the lab PCs and what was made for them) through the dashboard API only. It does not touch the database or the VM.

## What it removes

- Devices named `ORBIT-LAB-<letters/digits>` or `orbit-lab-*`, and any device in the room "Lab (test PCs)" (code LAB). The API has no hard delete, so they are **retired** (the rows stay, marked retired).
- Unknown / scan-found devices (not agent devices) with an IP in a lab network.
- Install codes whose label starts with "Ops test lab PCs" (**revoked**; the API has no delete).
- The software package "7-Zip" whose notes contain "Lab test package".
- Networks 10.0.2.0/24, 10.0.3.0/24 and 10.77.x.0/24 (never one that comes from a firewall).
- The room "Lab (test PCs)", only when no non-retired device is left in it.

Anything else is never selected. Near misses (for example a 7-Zip package without the lab note) are listed as "Refused" with the reason.

## What it keeps

- The **audit log**, on purpose.
- Jobs, screenshots and events of the lab devices (no delete API; they stay with the retired device rows).

## How to run

1. Preview (the default; nothing changes):
   `.\infra\host\Clear-OrbitLabData.ps1 -SkipCertCheck`
   It asks for the admin password and lists everything it would remove, grouped, with ids.
2. Read the list. Then remove:
   `.\infra\host\Clear-OrbitLabData.ps1 -SkipCertCheck -Apply`
   It shows the list again and asks you to type `CLEAN LAB` (exact). Anything else removes nothing.
3. Add `-LogBoard` to put one line under "## Log" in `docs/project/COORDINATION.md`.

Options: `-BaseUrl` (default `https://192.168.5.67:8443`), `-User` (default `admin`), `-PasswordFile` (a DPAPI file made by the same Windows user, instead of the prompt), `-SkipCertCheck` (accept the self-signed certificate for this script's requests only).

The script asks for the password again (step-up) when the server requires it, and never signs out, so other admin sessions stay open. A summary is printed at the end.

Test (no server needed): `powershell -File infra\host\tests\Test-ClearOrbitLabData.ps1`
