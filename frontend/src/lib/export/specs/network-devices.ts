// Network devices: switches, routers and firewalls, inferred switches, gateways not added yet, and all switch ports.
import { api } from '@/lib/api'
import { BRAND_LABEL } from '@/lib/firewall'
import { formatBps } from '@/lib/format'
import {
  modelLine,
  onlineView,
  portsLine,
  uplinkLabel,
  type GatewayNotAdded,
  type InferredSwitch,
  type NetRouter,
  type NetSwitch,
  type NetworkDevices,
} from '@/lib/network-devices'
import { formatErrorRate, portErrors, portStatus, speedLabel } from '@/lib/switch'
import type { SwitchPort } from '@/lib/types'
import { bps, defineSpec, duration, list, mono, num, pct, section, status, text } from '../fields'

type PortRow = SwitchPort & { switchName: string }

export const spec = defineSpec<NetworkDevices>({
  page: 'network-devices',
  title: 'Network devices',
  load: () => api.networkDevices(),
  sections: [
    section<NetworkDevices, NetSwitch>({
      key: 'switches',
      title: 'Switches',
      rows: (d) => d.switches,
      fields: [
        text('name', 'Name', (s) => s.name, { width: 'wide' }),
        mono('ip', 'IP address', (s) => s.ip),
        status('state', 'State', (s) => onlineView(s.online)),
        text('model', 'Model', (s) => modelLine(s.model, s.firmware), { width: 'wide' }),
        text('managed', 'Managed', (s) => (s.managed ? 'Yes' : 'No: no SNMP port data'), { optional: true }),
        text('ports', 'Ports', (s) => (s.managed ? portsLine(s.ports_up, s.ports_total) : null)),
        num('errors', 'Ports with errors', (s) => (s.managed ? s.error_ports : null)),
        text('uplink', 'Busiest uplink', (s) => uplinkLabel(s.busiest_uplink, formatBps), { optional: true }),
        duration('uptime', 'Uptime', (s) => s.uptime_seconds, { optional: true }),
      ],
      empty: 'No switches.',
    }),
    section<NetworkDevices, InferredSwitch>({
      key: 'inferred',
      title: 'Unmanaged switches (inferred)',
      optional: true,
      rows: (d) => d.inferred,
      fields: [
        text('via', 'Behind switch', (i) => i.via_switch_name),
        mono('port', 'Port', (i) => i.via_port),
        num('macs', 'MAC addresses', (i) => i.mac_count),
        num('known', 'Known devices', (i) => i.devices_known),
      ],
      empty: 'No unmanaged switches inferred.',
    }),
    section<NetworkDevices, NetRouter>({
      key: 'routers',
      title: 'Routers and firewalls',
      perm: 'firewalls.view',
      rows: (d) => d.routers,
      fields: [
        text('name', 'Name', (r) => r.name, { width: 'wide' }),
        mono('ip', 'IP address', (r) => r.ip),
        status('state', 'State', (r) => onlineView(r.online)),
        text('model', 'Model', (r) => modelLine(r.model ?? BRAND_LABEL[r.brand], r.firmware), { width: 'wide' }),
        text('wan', 'WAN up', (r) => (r.wan_total > 0 ? `${r.wan_up} / ${r.wan_total}` : null)),
        pct('cpu', 'CPU', (r) => r.cpu_pct, { optional: true }),
        pct('mem', 'Memory', (r) => r.mem_pct, { optional: true }),
        duration('uptime', 'Uptime', (r) => r.uptime_seconds, { optional: true }),
        text('gateway', 'Gateway of', (r) => list(r.gateway_for), { width: 'wide' }),
      ],
      empty: 'No routers or firewalls added yet.',
    }),
    section<NetworkDevices, GatewayNotAdded>({
      key: 'gateways',
      title: 'Gateways not added yet',
      description: 'Addresses PCs use as their gateway that are not a known router or firewall.',
      optional: true,
      rows: (d) => d.gateways_not_added,
      fields: [
        mono('ip', 'IP address', (g) => g.ip),
        num('devices', 'PCs', (g) => g.devices),
        text('networks', 'Networks', (g) => list(g.networks), { width: 'wide' }),
      ],
      empty: 'No gateways to add.',
    }),
    section<NetworkDevices, PortRow>({
      key: 'ports',
      title: 'Switch ports',
      description: 'Every port of every managed switch.',
      optional: true,
      rows: (d) => d.switches.flatMap((s) => s.ports.map((p) => ({ ...p, switchName: s.name }))),
      fields: [
        text('switch', 'Switch', (p) => p.switchName),
        mono('port', 'Port', (p) => p.name),
        status('state', 'Status', (p) => portStatus(p)),
        text('speed', 'Speed', (p) => speedLabel(p.speed_mbps), { width: 'narrow' }),
        bps('rx', 'In', (p) => (p.oper_up ? p.rx_bps : null)),
        bps('tx', 'Out', (p) => (p.oper_up ? p.tx_bps : null)),
        text('errors', 'Errors', (p) => (portErrors(p) > 0 ? formatErrorRate(portErrors(p)) : null), { width: 'narrow' }),
        text('device', 'Connected', (p) => p.connected_device?.hostname ?? (p.uplink ? 'Uplink' : null), { width: 'wide' }),
        text('neighbor', 'LLDP neighbour', (p) => p.neighbor, { optional: true, width: 'wide' }),
      ],
      empty: 'No port data yet.',
    }),
  ],
})
