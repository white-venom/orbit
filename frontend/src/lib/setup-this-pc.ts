/**
 * Request 152: a PC that opens the dashboard needs the names orbit / mesh.orbit (the office has no DNS server, so
 * they come from the hosts file) and must trust the Orbit certificate. PCs with PC Helper get the names; a staff PC
 * without it does not, so https://orbit:8443 fails and the remote tab says "mesh.orbit could not be found".
 * The one-time fix is the script below (a copy of agent/tools/Set-OrbitDashboardPC.ps1), run once as administrator.
 */
export const SETUP_SCRIPT_URL = '/orbit-setup-this-pc.ps1'
export const SETUP_SCRIPT_NAME = 'orbit-setup-this-pc.ps1'

/** The command to run in PowerShell "as administrator" after the download (Downloads folder). */
export const SETUP_COMMAND = `powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\\Downloads\\${SETUP_SCRIPT_NAME}"`

/** True when the dashboard was opened by an IP address: such a PC most likely lacks the Orbit names. */
export function openedByIp(host: string = typeof window === 'undefined' ? '' : window.location.hostname): boolean {
  // 127.x is this machine itself (tests, a developer), never an office PC opening the dashboard.
  return /^\d{1,3}(\.\d{1,3}){3}$/.test(host) && !host.startsWith('127.')
}
