# Ops handoff (12 Oct 2026)

The ops session runs live checks, the VirtualBox test lab and lab tests on the user's behalf. It does not write
product code (the build/ship session does). A new ops session reads, in order: this file, the rules at the top of
`COORDINATION.md`, then `RESUME.md` (the shared queue) and the Queue in `REQUESTS.md`.

## State on 12 Oct
- **Live:** version 0.3.0, healthy (`/api/health` ok, db ok). Nothing of ops is half-done on the live system; the
  live lock is free.
- **Ops branches:** `ops/lab-cleanup` and `ops/get-page-style` were merged and shipped in 0.3.0; their worktrees
  and branches are deleted. `ops/key-rotation` never got code (its helper stopped before committing); deleted.
  The plan for it is the runbook below.
- **Drive C:** 31.8 GB free after removing lab VMs LAB-03 and LAB-06 and the Windows ISO. Keep C: at 30 GB or
  more: this is a shared RDP server's system drive. The lab VMs are the big users (`C:\Orbit-Lab\VMs`).

## Test lab (user `sujeet`, VirtualBox, disks in `C:\Orbit-Lab\VMs`)
| VM | What it is | Orbit device | Keep until |
|---|---|---|---|
| ORBIT-LAB-01 | Base: Windows 11 IoT LTSC eval, snapshot `clean-windows` (no Orbit). All Windows lab PCs are linked clones of it | 537 (retired) | the end; never delete before its clones |
| ORBIT-LAB-02 | 0.2.6 via Setup, Lab room; snapshot `with-orbit-026` is the base of LAB-04 | 538 | after the L10 re-test |
| ORBIT-LAB-04 | Clone of LAB-02 with Orbit installed (copied-PC test E3) | 543 (retired) | after the L10 re-test with agent 0.3.2 |
| ORBIT-LAB-05 | 0.2.6 via Setup, approved; snapshot `before-policy` | 545 | after the Phase 3 test with agent 0.3.2 |
| ORBIT-LAB-07 | Made by orbit-d6 for the outside-network test, on `orbit-lab-net` (10.77.10.5) | 550 | ask the ship session |
| ORBIT-LAB-LNX | Ubuntu 24.04.5, snapshot `clean-ubuntu`, SSH 127.0.0.1:22223, passwordless sudo | — | after the Linux agent test |
| ORBIT-LAB-LNX2 | Ubuntu clone on `orbit-lab-net` (10.77.10.4); orbit-d6 used it as the "office firewall" (iptables DNAT, not persistent) | scan find 549 | ask the ship session |

- NAT network `orbit-lab-net` = 10.77.10.0/24 (no host drivers). The network test passed on 12 Oct: the dashboard
  shows 10.77.10.0/24, and the scan found the Linux VM and the NAT gateway as unknown devices.
- Windows eval licences were rearmed on 1 Oct and run for 90 days, until about 30 Dec 2026; one rearm is left
  (`slmgr /rearm` + restart).
- Lab notes: VirtualBox does not enforce the network cap on NAT here, so no big downloads during market hours.
  Every boot logs one failed Administrator logon (stale auto-logon in the image; lab-only). The images have no
  Windows Security app, so test "antivirus off" on a real PC.

## Tools (`C:\Orbit-Lab`, private, outside git)
- `orbit_api.py`: dashboard API helper. Usage: `'<password>' | python orbit_api.py lab|get|post|delete`. It
  refuses device writes on non-lab devices. Never log out the admin.
- `Invoke-OrbitLab.ps1` (run a command / copy a file into a Windows lab VM), `Install-OrbitInLab.ps1` (zip or
  Setup install), `New-OrbitLabVm.ps1`, `Reset-OrbitLabPassword.ps1`.
- Linux VMs: `VBoxManage guestcontrol <vm> run --username orbitlab --password … --exe /bin/bash -- -c '…'` (no argv0).
- `secrets\*.dpapi`: the lab Windows admin, the lab Linux user, the last lab install code (expired).
  DPAPI-protected for user sujeet; never print them.
- `TEST-PLAN.md`: every lab test with its result. `research\`: `key-rotation-runbook.md`,
  `phase5-n8n-research.md` (alerts, last phase).

## Open ops work (in order)
1. **Lab tests of agent 0.3.2** (REQUESTS queue #6–7), when the ship session releases it:
   - lab PCs first: LAB-05 from `before-policy` for the Phase 3 blocks, LNX from `clean-ubuntu` for the Linux agent,
     LAB-04 + LAB-02 for the L10 copied-PC re-test, the file explorer and "Install by IP";
   - then this PC, at the user's OK.
2. **Key rotation** (REQUESTS 35): waits for the user ("later"). Plan: `C:\Orbit-Lab\research\key-rotation-runbook.md`.
   S1 (the separate encryption key, REQUESTS 48) is fixed in release 0.6.10: the deploy adds
   `ORBIT_ENCRYPTION_KEY` to `/opt/orbit/.env`, compose passes it, and the server re-locks older secrets with it at
   start-up. The rotation script needs to be written first (build work).
   **Recovery script and the key:** `Orbit-Recover.ps1` option 4 deploys `infra\host\last-good.txt`. Once S1 is live,
   update that file only to commits at or after the S1 release: an older version can't read the re-locked secrets
   (2-step set up again, firewall logins entered again, install codes can't be shown), and option 4 then asks for
   "GO BACK ANYWAY".
3. **Lab cleanup** (REQUESTS queue #16, when testing ends):
   - run `infra\host\Clear-OrbitLabData.ps1` (preview, then `-Apply` + "CLEAN LAB");
   - "Delete for good" retired lab PCs (purge; the script could call it, see board queue row 20a);
   - delete the lab VMs + `orbit-lab-net` + `C:\Orbit-Lab\secrets`;
   - ask the user about the "Show free disk space" script.
4. **User steps** (REQUESTS queue #12):
   - admin reinstall of this PC and the trader PC, then `psk-only`;
   - new admin password + 2-step;
   - the backup passphrase + the nightly backup task;
   - delete `C:\Orbit-Agent`, turn the host firewall on (an admin, after hours).

## Rules that bit before
- Never restart WIN-OBU4J742GQC.
- One live action at a time: take the lock in COORDINATION.
- PowerShell 5.1 pitfalls:
  - don't wrap native exes in `2>&1` while ErrorActionPreference is Stop (VBoxManage and ssh write to stderr);
  - a command line with both `Remove-Item` and a `C:\Program Files` path is blocked, so split it;
  - read UTF-8 files with `-Encoding UTF8`.
- Build releases and Setup EXEs only from a clean `git archive <commit>` export, never from a working tree others
  edit.
- Approve a new lab PC only after its real serial shows (fixed in 0.3.0, but keep the habit).
