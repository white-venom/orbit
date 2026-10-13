# Copy to Install-Orbit.settings.psd1 (same folder) and fill in. Used when Install-Orbit.ps1 runs
# without parameters (double-click, GPO startup script). Relative paths are relative to this folder.
# Every key is optional: without this file the installer uses the defaults shown here.
@{
    # IPs of the Orbit host (WIN-OBU4J742GQC). Candidates on the PC's own subnet are tried first,
    # then the rest in this order. Main LAN first, the directly attached 192.168.72.x LAN second.
    OrbitServer    = @('192.168.5.67', '192.168.72.67')

    # Main = Zabbix 10051 + HTTPS 8443 (normal). Alt = Zabbix 20051 + HTTPS 9443 (orbit-test while
    # orbit-live also runs).
    PortSet        = 'Main'

    # Files in installer\bin\ (see bin\README.md). Leave these out to auto-detect:
    #   Zabbix MSI : newest bin\zabbix_agent2-*-windows-amd64-openssl.msi (signer must be Zabbix SIA)
    #   Mesh agent : the only bin\meshagent*.exe
    #   Root CA    : bin\orbit-root-ca.crt
    # ZabbixMsiPath = 'bin\zabbix_agent2-7.0.31-windows-amd64-openssl.msi'
    # MeshAgentPath = 'bin\meshagent64-Orbit.exe'
    # RootCaPath    = 'bin\orbit-root-ca.crt'

    # Or download the MeshCentral agent instead of MeshAgentPath (needs TrustRootCa = $true below).
    # id=4 = Windows x64 background service. Use port 9443 with PortSet 'Alt'.
    # MeshInstallUrl = 'https://mesh.orbit:8443/meshagents?id=4&meshid=<meshid>&installflags=0'

    # Add the Orbit root CA to this PC's Windows trust store, so browsers trust https://orbit:8443.
    # ONLY on the PCs of people who open the dashboard (admins). The agent itself doesn't need it.
    # TrustRootCa = $true

    # Zabbix pre-shared key: encrypts the agent's traffic and stops other LAN devices from sending data in
    # this PC's name. bin\orbit-zabbix.psk is used automatically when present (never commit it).
    # ZabbixPskPath     = 'bin\orbit-zabbix.psk'
    # ZabbixPskIdentity = 'orbit-agents'

    # auto | pc | server | rdp_server
    Role           = 'auto'

    # T11: by default the installer adds exactly Orbit's own folders to Windows Security's allowed list and checks them
    # (docs/setup/antivirus-allow-pc-helper.md). $true = don't (and remove Orbit's earlier ones).
    # NoDefenderExclusion = $true
}
