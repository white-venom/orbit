# Orbit — test-phase shortcuts to change before the rollout

*Last updated: 2026-09-28 (Phase 2 security prerequisites)*

During testing we take a few shortcuts on purpose (simple passwords, the test VM as the live system, and so on). Each one is listed here, so none is forgotten. **Go through this list before the department rollout** (build step 2) and tick every row.

Rule: whenever a new testing shortcut is taken, add a row here in the same commit. No passwords or secrets in this file; describe them ("the short test password") instead.

| # | Shortcut taken for testing | Since | Change it to | How | Done |
|---|---|---|---|---|---|
| 1 | The agent update signing key has a short, simple test passphrase (12 digits) | 2026-09-28 | A strong passphrase (long, random, stored in a password manager) | `.\infra\tools\New-OrbitAgentSigningKey.ps1 -Rotate -WithPassphrase`, then publish the next agent version with `Publish-OrbitAgentUpdate.ps1 -UsePreviousKey` so every PC moves to the new key (`docs/setup/07-agent-updates.md`). Delete the previous key files once all PCs run it. | ⬜ |
| 2 | The signing key exists only on this PC (DPAPI, user `sujeet`) | 2026-09-28 | A backup of the key and its passphrase kept offline | Copy `E:\Orbit-VM\secrets\orbit-agent-signing.*` to an encrypted USB stick, and note the passphrase separately. Do it right after row 1, with the new key. | ⬜ |
| 3 | The dashboard `admin` account has a short, simple test password | 2026-09-27 | A strong password, plus 2-step verification for both super admins | Settings → Change password (or `infra\host\Set-OrbitAdminPassword.ps1`), then Settings → 2-step verification | ⬜ |
| 4 | The test VM `orbit-test` (4 vCPU, 6 GB RAM) runs as the live system | 2026-09-25 | The VM `orbit-live` (6 vCPU, 10 GB RAM, 150 GB disk) | Create it at the department rollout (`docs/setup/02-create-vm.md`), then move the data or start fresh. Only one VM can own the forwarded ports at a time. | ⬜ |
| 5 | Nightly backups stay inside the VM | 2026-09-25 | A copy on another machine every night | Schedule `infra\host\Pull-OrbitBackup.ps1` on the host (or on the Xeon), and test one restore | ⬜ |
| 6 | Browser smoke tests accept the VM's internal HTTPS certificate (`ORBIT_E2E_INSECURE=1`) | 2026-09-28 | Nothing to change on the server; it's a test-only switch | Install the Orbit root CA on the admin PCs, so browsers trust `https://orbit:8443` without a warning | ⬜ |
| 7 | Zabbix agents talk to Zabbix unencrypted, and any LAN device can auto-register | 2026-09-25 | Pre-shared key (PSK) only | `docs/security-review.md` → "Zabbix encryption": `Set-OrbitZabbixPsk.ps1 -Mode both`, reinstall agents with `bin\orbit-zabbix.psk`, then `-Mode psk-only`. The key file exists since 2026-09-28 (not in git); the dry run showed the 2 hosts that change. | ⬜ |
| 8 | MeshCentral agents skip the server certificate check (`ignoreAgentHashCheck`) | 2026-09-25 | The check on, with a fixed certificate for `mesh.orbit` | Built 2026-09-28: deploy with `Update-OrbitVM.ps1`, then `infra\host\Test-OrbitMeshTls.ps1` must end with `RESULT: OK` with both test agents connected. Rollback: `sudo orbit-mesh-hashcheck off` in the VM | ⬜ (tick once the check says OK) |
| 9 | Test PCs installed before 2026-09-28 trust the Orbit root CA for every website | 2026-09-25 | Only the PCs of dashboard users trust it | Removal command in `docs/security-review.md` → "Live steps" 3; new admin PCs: installer `-TrustRootCa` | ⬜ |
| 10 | Syslog (UDP 514) and SNMP traps (UDP 162) are accepted from every private address | 2026-09-25 | Only the firewalls' and switches' management IPs | `Set-NetFirewallRule` line in `docs/security-review.md` → "Live steps" 5 (admin, no effect on RDP users) | ⬜ |
| 11 | MeshCentral account(s) without 2-step verification. The config forces it since 2026-09-28, but MeshCentral only nags in its web UI until the account enrols | 2026-09-28 | Every MeshCentral account enrolled with an authenticator app, backup codes kept offline | Click list in `docs/security-review.md` → "Live steps" 6 (and `docs/setup/03-inside-vm.md` section 9) | ⬜ |
| 12 | The MeshCentral image is `latest`, so a deploy may pull a newer version whose log text the certificate check relies on | 2026-09-28 | A pinned version (1.2.6 runs today) | Set `MESHCENTRAL_IMAGE` in the VM's `.env` to a tested version tag, after checking the tag exists | ⬜ |
