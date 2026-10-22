# Signing PC Helper releases from the dashboard

Admin → **Agent updates** → **Signing** (super admins only). Pair the Orbit Signer once; after that, a new PC Helper
release is: type the signing passphrase, click **Sign and publish**.

What stays the same: the update signing key never leaves the Orbit PC (`E:\Orbit-VM\secrets`, DPAPI, only the
operator's Windows account can open it). The browser encrypts the passphrase for the Orbit PC, so the Orbit server
never sees it in clear text, and deletes even the encrypted copy as soon as the Orbit PC picks the job up.

## Pair once (about 2 minutes)

1. In the dashboard: Agent updates → Signing → **Pair the signer** ("confirm it's you"). It shows a command with a
   one-time code (works once, for 10 minutes).
2. On the Orbit PC (`WIN-OBU4J742GQC`), signed in as **the operator** (`sujeet`, the Windows user who owns the
   signing key), open PowerShell in the Orbit folder (`C:\Users\SUJEET\Downloads\Orbit`) and paste the command:

   ```powershell
   .\infra\host\signer\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://192.168.5.67:8443
   ```

   No admin rights. It makes the signer's own key, pairs it, saves the key and the token DPAPI-protected next to the
   signing key, and registers the task **Orbit Signer** (starts at your logon, hidden). It opens no port: the signer
   only connects out to Orbit, like the PCs.
3. The tab shows **Signer ready** within a minute.

## Sign and publish

1. Raise `agent\VERSION` and push to main as usual. The tab shows **Version on main** (the signer reads origin/main
   every 5 minutes) and says **Already released** when that version is on the Orbit server already.
2. Check the notes (prefilled from the newest commit that touched `agent\`), type the **signing key passphrase**
   (the eye shows what you typed), keep or untick:
   - **Use for new installs**: Install agent, 1-hour links and Orbit Setup give the new version.
   - **Publish Orbit Setup**: the new Orbit Setup goes to the Orbit server and the public download page.
3. **Sign and publish** ("confirm it's you"). The steps tick off live (a few minutes):
   get the code from main (a clean folder `C:\Users\SUJEET\Downloads\Orbit-release` at origin/main) → build Orbit
   Setup → sign the release → upload and check it (the same checks as "Upload release") → Orbit Setup to the Orbit
   server → the public page.
4. Then roll it out on the **Updates** tab (test PCs first), as before.

A wrong passphrase shows **Wrong passphrase**; **Try again**. After 5 wrong passphrases in an hour, signing is
locked for an hour (in the audit log). A failing step stops the job with its reason; the full output is in
`%LOCALAPPDATA%\Orbit\Signer\logs\job-<id>.log` on the Orbit PC (never the passphrase).

## If the Orbit PC is off or nobody is signed in

The tab shows **Signer offline** with when it was last seen. The signer runs only while the operator is signed in
to the Orbit PC (it starts at logon). Sign in there (an RDP session is enough), wait a minute, try again. A job
nobody picks up within 10 minutes expires by itself, and its encrypted passphrase is deleted.

The manual way still works the same: `New-OrbitRelease.ps1` on the Orbit PC, then **Upload release**
(`07-agent-updates.md`).

## Unpair

- On the dashboard: Signing → **Unpair** ("confirm it's you"). The signer can no longer sign.
- On the Orbit PC, to remove its task and files too:

  ```powershell
  .\infra\host\signer\Install-OrbitSigner.ps1 -Uninstall
  ```

**Pair again** (new Orbit PC, other operator account) replaces the old signer; its token stops working.

## Before rollout

A strong signing passphrase is the last guard here (anyone with a super admin login and "confirm it's you" can ask
for a release): set it first (`Set-OrbitSigningPassphrase.ps1`, BEFORE-ROLLOUT rows 41 and 42), and keep 2-step
login on for the super admins.
