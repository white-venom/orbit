# If Orbit is down

The dashboard (https://192.168.5.67:8443) doesn't open, or it shows an error. Nothing is lost: PCs keep working, and
they send their data again when Orbit is back.

**Do this on the Orbit PC (WIN-OBU4J742GQC), signed in as `sujeet`:** double-click **Orbit-Recover** on the Desktop.
A window opens with a menu. Type the number, press Enter, and type **Y** when it asks. Try the steps in this order and
stop as soon as it says **"The dashboard is back: OK"**.

| Step | What it does | How long |
|---|---|---|
| **1 Check** | Looks at the dashboard and the Orbit VM. Changes nothing. | a few seconds |
| **2 Start Orbit** | Starts the Orbit VM when it is not running (e.g. after a power cut). | 2–4 minutes |
| **3 Restart the services** | Starts the parts of Orbit in the VM that have stopped. Open remote sessions may drop for a moment. | 1–4 minutes |
| **4 Go back to the last working version** | Puts back the last version IT checked. Only when 1–3 did not help. The data stays. | 5–10 minutes |

**Step 4 asks for `GO BACK ANYWAY`?** That version is older than the change of the secrets key. Going back means:
everyone with 2-step login sets it up again, firewall logins are entered again, and install codes still work but can't
be shown. Type it only if IT says so.

**What it never does:** restart this PC, change its network, or need an admin password. People working on this PC
are not affected.

**Still down after step 4?** Leave the window open (IT needs what it shows) and call IT. The Orbit VM is backed up
every night, so it can also be started on another PC.

For IT: the script is `infra\host\Orbit-Recover.ps1` (launcher `infra\host\Orbit-Recover.cmd`, copied to the Desktop);
the version for step 4 is the first line of `infra\host\last-good.txt`; tests `infra\tests\Test-OrbitRecover.ps1`.
