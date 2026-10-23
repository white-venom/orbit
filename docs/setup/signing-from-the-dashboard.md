# Signing PC Helper releases from the dashboard

Admin → **Agent updates** → **Upload release** (super admins only). One short dialog, three steps. There is no
separate Signing tab any more (an old `?tab=signing` link opens the same dialog).

What stays the same: the update signing key never leaves the Orbit PC (`E:\Orbit-VM\secrets`, DPAPI, only the
operator's Windows account can open it). The browser encrypts the signing password for the Orbit PC, so the Orbit
server never sees it in clear text, and deletes even the encrypted copy as soon as the Orbit PC picks the job up.

## Upload release (every time)

1. Click **Upload release**. **Step 1, What to publish:**
   - **Build and sign the newest PC Helper** (the default): no file. The Orbit PC builds it from the latest code on
     main and shows the version, for example "PC Helper 0.7.2 is ready to build". If that version is already
     uploaded, it says so and waits for you to raise `agent\VERSION` on main.
   - **Upload a signed release file**: pick an `Orbit-Release-<version>.zip` that was built and signed elsewhere
     (`New-OrbitRelease.ps1`). Click **Upload**; Orbit checks every signature and hash.
2. **Step 2, Signing password** (build only): type the password of the signing key (the eye shows what you typed).
   Under **More options**: use the version for new installs, build Orbit Setup and update the download page (both
   on by default), and the release notes (prefilled from the newest change to the PC Helper). Click **Build and
   sign**.
3. **Confirm it's you**: Orbit asks for your admin password only when your last confirmation (a few minutes) has run
   out. Then the steps tick off live (a few minutes): get the code from main → build Orbit Setup → sign the release →
   upload and check it → Orbit Setup to the Orbit server → the public page. The public page is best effort: if Vercel fails (for example the CLI is not logged in) the release still succeeds and the step shows "the public setup page was not updated: <reason>; run infra\tools\Publish-OrbitSetupSite.ps1 by hand". Set `"no_public_page": true` in the signer settings (`orbit-signer.json`) to turn it off. The same applies to `New-OrbitSetupExe.ps1 -Upload` / `-UploadOnly` run by hand (switch `-NoPublicPage`).
4. **Done**: choose **Upload only** (nothing changes on the PCs) or **Roll out to all PCs** (the new version for new
   installs, then automatic updates take it to every PC, pilot devices first).

You can close the dialog while it builds: open **Upload release** again and the steps show again.

## Pair once (about 2 minutes, only the first time)

If the Orbit PC is not paired yet, step 1 goes on to the pairing inside the dialog:

1. Click **Pair the Orbit PC** ("confirm it's you"). It shows a one-line PowerShell command with a one-time code
   (works once, for 10 minutes) and a **Copy** button. The command uses the name `orbit` (the dashboard
   certificate is issued for that name, not for an IP address).
2. On the Orbit PC (`WIN-OBU4J742GQC`), signed in as **the operator** (`sujeet`, the Windows user who owns the
   signing key), open PowerShell in the Orbit folder (`C:\Users\SUJEET\Downloads\Orbit`) and paste it:

   ```powershell
   .\infra\host\signer\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://orbit:8443
   ```

   No admin rights. It makes the signer's own key, pairs it, saves the key and the token DPAPI-protected next to the
   signing key, and registers the task **Orbit Signer** (starts at your logon, hidden). It opens no port: the signer
   only connects out to Orbit, like the PCs.
3. The dialog continues by itself to the signing password within a minute.

## When something goes wrong

Every error shows in plain words on the step where it happened, with **Try again** or **Back**:

| You see | What to do |
|---|---|
| The signing password is wrong | Type it again. After 5 wrong passwords in an hour, signing is locked for an hour. |
| The Orbit PC's signer is not running | Sign in to the Orbit PC as the operator (an RDP session is enough), wait a minute. A job nobody picks up within 10 minutes expires, and its encrypted password is deleted. |
| The Orbit PC is not paired yet | Pair it (above). |
| This version is already uploaded | Versions never change: raise `agent\VERSION` and build again. |
| Not a signed Orbit release | Build the file again with `New-OrbitRelease.ps1` on the Orbit PC. |
| The file is too large, or the connection was lost | Pick the file again / check the network. |
| The "Confirm it's you" window was closed | Try again and enter your admin password. |
| Too many tries | Wait a minute. |

Anything else shows the server's own text. A failing build step stops the job with its reason; the full output is in
`%LOCALAPPDATA%\Orbit\Signer\logs\job-<id>.log` on the Orbit PC (never the password).

The manual way still works: `New-OrbitRelease.ps1` on the Orbit PC, then **Upload release** → **Upload a signed
release file** (`07-agent-updates.md`).

## Unpair

- In the dialog, step 1 (Build and sign): **Unpair the Orbit PC** ("confirm it's you"). The signer can no longer sign.
- On the Orbit PC, to remove its task and files too:

  ```powershell
  .\infra\host\signer\Install-OrbitSigner.ps1 -Uninstall
  ```

Pairing a new Orbit PC or operator account replaces the old signer; its token stops working.

## The Agent updates page

The sections are drop-downs (click or press Enter/Space): Automatic updates, Releases, Windows PC Helper versions,
Linux agent versions, Windows rollouts, Linux rollouts, Windows devices, Linux devices. Each shows a count. Automatic
updates and Windows rollouts start open; the others start closed unless they need a look (a paused or failed
update, a failed device). Open or closed is remembered per browser.

## Before rollout

A strong signing password is the last guard here (anyone with a super admin login and "confirm it's you" can ask
for a release): set it first (`Set-OrbitSigningPassphrase.ps1`, BEFORE-ROLLOUT rows 41 and 42), and keep 2-step
login on for the super admins.
