# Copy to Install-Orbit.settings.psd1 (same folder) and fill in. Used when Install-Orbit.ps1 runs
# without parameters (double-click, GPO startup script). Relative paths are relative to this folder.
@{
    # Orbit VM addresses in order of preference: head office LAN IP first, then VPN / other route.
    OrbitServer    = @('192.168.10.50')

    # Files placed in installer\bin\ by the admin:
    ZabbixMsiPath  = 'bin\zabbix_agent2-7.0-windows-amd64-openssl.msi'
    MeshAgentPath  = 'bin\meshagent64-Orbit.exe'

    # Or download the MeshCentral agent instead of MeshAgentPath (certificate must be trusted):
    # MeshInstallUrl = 'https://orbit/meshagents?id=4&meshid=...&installflags=0'

    # auto | pc | server | rdp_server
    Role           = 'auto'
}
