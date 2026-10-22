# Orbit Host Guard

*Request 137 (22 Oct 2026). The firewall team doesn't open a port to the internet. Instead, one cable from each office network goes into the Orbit PC, so the PCs on that network reach Orbit on their own network, the way 192.168.72.x does today.*

## What it does
It runs as a SYSTEM scheduled task (`\Orbit\Orbit Host Guard`): at start-up, every minute, and 10 seconds after a network connects. Each run takes about 1.5 s. On each run it:

- finds the **main card**, the one with 192.168.5.67. If that card isn't found, no gateway is touched.
- keeps the **default gateway only on the main card**. A gateway on any other card (fixed or from DHCP) is removed, because two gateways can break internet and RDP for the people who use this PC.
- keeps **IP routing between the cards off**, so Windows never passes traffic from one office network to another. The firewall team's separation stays.
- writes the status to `C:\ProgramData\Orbit Host\hostguard.json`. The log is `hostguard.log` in the same folder, one line per change.

It never changes the main card, never turns a card off and never restarts anything.

**Orbit Host** (Start menu) is the status window. It shows each network card, its address, its gateway, whether Orbit answers on it (TCP 8443 and 10051), and any warning. It has an **Open dashboard** button. It only reads the status file.

Orbit's VirtualBox port rules already listen on every card of this PC, so a new card works for Orbit as soon as it has an address.

## Install (admin, once, about 2 minutes; no restart, no network drop)
1. Copy this folder (`infra\host\hostguard`) to the Orbit PC, e.g. `C:\Users\SUJEET\Downloads\Orbit\infra\host\hostguard`.
2. Open PowerShell **as administrator** in that folder and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\Install-OrbitHostGuard.ps1 -DesktopUser sujeet
   ```
   It first shows what it would change, then registers the task and runs it once.
   - To only watch first: add `-ReportOnly`. The window then lists "Would change …" and nothing is changed. Run again without it to let the guard fix things.
3. Open **Orbit Host** from the Start menu (or the desktop). It should say **All good**.

Remove: `.\Install-OrbitHostGuard.ps1 -Uninstall`. The task, program and shortcuts go; the network settings stay as they are.

## When the firewall team plugs in a cable
- Ask them for a **fixed address without a gateway** on the new card (for example 192.168.2.67/24). If the card gets DHCP with a gateway, the guard still removes the gateway after each renewal, and the window shows a warning.
- In **Orbit Host**, the new card should show its address, gateway "none", and Orbit answers "yes".
- The PCs on that network find Orbit by themselves through PC Helper (request 137, part 2). Nobody types the new address anywhere.

## Test
`infra\host\tests\Test-OrbitHostGuard.ps1`: no admin needed, changes nothing; 23 checks.
