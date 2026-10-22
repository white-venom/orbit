# Orbit Host Guard

*Request 137 (22 Oct 2026). The firewall team doesn't open a port to the internet. Instead, one cable from each office network goes into the Orbit PC, so the PCs on that network reach Orbit on their own network, the way 192.168.72.x does today.*

## What it does
It runs as a SYSTEM scheduled task (`\Orbit\Orbit Host Guard`): at start-up, every minute, and 10 seconds after a network connects. Each run takes about 1.5 s. On each run it:

- finds the **main card**, the one with 192.168.5.67. If that card isn't found, no gateway is touched.
- keeps the **default gateway only on the main card**. A gateway on any other card (fixed or from DHCP) is removed, because two gateways can break internet and RDP for the people who use this PC.
- removes **IPv6 default gateways** on the other cards as well.
- gives a card that can get a gateway (DHCP, or it has one) the **lowest priority (metric 5000)**, so even in the minute before the guard removes a returning gateway, the main card's gateway wins.
- keeps **IP routing between the cards off**, so Windows never passes traffic from one office network to another. The firewall team's separation stays.
- writes the status to `C:\ProgramData\Orbit Host\hostguard.json`. The log is `hostguard.log` in the same folder, one line per change.

It never changes the main card, never turns a card off and never restarts anything. It writes its status only into a folder that SYSTEM or Administrators own and nobody else can change. The installer sets that up, and replaces a folder another account made first. Otherwise it still keeps the network rules, but writes no status.

"Orbit answers" means Orbit's health page answers on that address (HTTPS 8443) and the Zabbix port (10051) is open. An open port alone is not enough, because VirtualBox accepts connections even while the VM's services are down.

**Orbit Host** (Start menu) is the status window. It shows each network card, its address, its gateway, whether Orbit answers on it (TCP 8443 and 10051), and any warning. It has an **Open dashboard** button. It only reads the status file.

Orbit's VirtualBox port rules already listen on every card of this PC, so a new card works for Orbit as soon as it has an address.

## Install (admin, once, about 2 minutes; no restart, no network drop)
1. Use this folder (`infra\host\hostguard`) from the Orbit repo on the Orbit PC. The installer copies `Orbit-HostGuard.ps1` and builds `Orbit Host.exe` from `OrbitHostApp.cs` here, so these must be the files from the repo.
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
  - Every 5 minutes, PC Helper's "Orbit Door" task checks that the Orbit address still answers.
  - When it stops answering, PC Helper tries the other addresses it knows, the ones on its own network first.
  - After 3 checks in a row without Orbit (about 15 minutes), and at most once every 30 minutes, it searches its own network: private /22 to /30 only, recent neighbours first, 64 addresses at a time, after a random wait.
  - Each machine it finds there must pass the Orbit certificate check before the `orbit` name points at it. The address is kept in `C:\ProgramData\Orbit\orbit-servers.json`.
  - Orbit Setup searches the same way when nothing else answers.

## Test
`infra\host\tests\Test-OrbitHostGuard.ps1`: no admin needed, changes nothing; 31 checks. PC side: `agent\tests\Test-Door.ps1` (51) and Orbit Setup `/selftest` (148).
