# Orbit — test-phase shortcuts to change before the rollout

*Last updated: 2026-09-28*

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
