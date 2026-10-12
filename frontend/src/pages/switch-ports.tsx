// Managed switch ports (req 20): a compact port map plus a sortable table.
import { Link } from 'react-router-dom'
import { Network } from 'lucide-react'
import { cn } from '@/lib/utils'
import { DASH, formatBps, formatDuration } from '@/lib/format'
import type { StatusKind } from '@/lib/status'
import type { DeviceDetail, SwitchPort, SwitchPortRef } from '@/lib/types'
import { formatErrorRate, portErrors, portState, portStatus, portSummary, speedLabel, type PortState } from '@/lib/switch'
import { Card, CardHeader } from '@/components/ui/card'
import { StatusBadge, StatusText, statusTextClass } from '@/components/ui/status'
import { EmptyState } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Mono } from '@/components/domain'
import { OverflowList } from '@/components/overflow-list'

const STATE_ORDER: Record<PortState, number> = { up: 0, down: 1, disabled: 2 }

const tileBg: Record<StatusKind, string> = {
  ok: 'bg-ok-soft border-transparent',
  warn: 'bg-warn-soft border-transparent',
  crit: 'bg-crit-soft border-transparent',
  info: 'bg-info-soft border-transparent',
  unknown: 'bg-surface-2 border-transparent',
}
const dotBg: Record<StatusKind, string> = {
  ok: 'bg-ok-dot',
  warn: 'bg-warn-dot',
  crit: 'bg-crit-dot',
  info: 'bg-info-dot',
  unknown: 'bg-unknown-dot',
}

/** "GE21" and "Port 21" stay as they are; long names such as "GigabitEthernet1/0/21" show "1/0/21". */
function tileName(name: string): string {
  if (name.length <= 8) return name
  const m = name.match(/(\d+(?:\/\d+)*)$/)
  return m ? m[1] : name.slice(0, 8)
}

/** "Connected to HO-SR-SW02 port GE23" — used in a PC's Status card. */
export function SwitchPortLink({ portRef }: { portRef: SwitchPortRef }) {
  return (
    <span>
      Connected to{' '}
      <Link to={`/devices/${portRef.switch_id}`} className="font-mono text-[12.5px] text-link hover:underline">
        {portRef.switch_name}
      </Link>{' '}
      port <Mono>{portRef.port_name}</Mono>
    </span>
  )
}

function PortTile({ p }: { p: SwitchPort }) {
  const status = portStatus(p)
  const state = portState(p)
  const errors = portErrors(p) > 0
  return (
    <li
      className={cn(
        'flex min-h-16 flex-col gap-0.5 rounded-sm border px-1.5 py-1 text-xs',
        state === 'disabled' ? 'border-dashed border-border-strong bg-surface' : tileBg[status.kind],
      )}
    >
      <span className="font-mono font-medium text-text">
        <span className="sr-only">Port </span>
        {tileName(p.name)}
      </span>
      <span className={cn('inline-flex items-center gap-1 font-medium', state === 'disabled' ? 'text-subtle' : statusTextClass[status.kind])}>
        <span className={cn('size-1.5 shrink-0 rounded-full', dotBg[status.kind])} aria-hidden />
        {status.label}
      </span>
      {errors || p.uplink ? (
        <span className="flex flex-wrap gap-x-1.5">
          {errors ? <span className="font-medium text-warn">Errors</span> : null}
          {p.uplink ? <span className="text-muted">Uplink</span> : null}
        </span>
      ) : null}
    </li>
  )
}

export function ConnectedCell({ p }: { p: SwitchPort }) {
  if (p.connected_device)
    return (
      <Link to={`/devices/${p.connected_device.id}`} className="font-mono text-[12.5px] text-link hover:underline">
        {p.connected_device.hostname}
      </Link>
    )
  // Every learned MAC address is reachable: "+N" (or the count on an uplink) opens the full list.
  const macs = p.macs.map((m) => ({ key: m, label: m }))
  if (p.uplink)
    return (
      <span className="inline-flex items-center gap-1 text-muted">
        Uplink
        {p.neighbor ? (
          <>
            {' to '}
            <Mono className="text-text">{p.neighbor}</Mono>
          </>
        ) : null}
        {p.macs.length > 0 ? (
          <>
            <span className="text-subtle">·</span>
            <OverflowList items={macs} shown={0} mono noun={['MAC address', 'MAC addresses']} title={`MAC addresses on port ${p.name}`} />
          </>
        ) : null}
      </span>
    )
  if (p.macs.length > 0)
    return (
      <span className="inline-flex max-w-full items-center gap-1.5 text-muted">
        {p.macs.length === 1 ? 'Unknown device' : 'Unknown devices'}
        <OverflowList items={macs} shown={1} mono noun={['MAC address', 'MAC addresses']} title={`MAC addresses on port ${p.name}`} />
      </span>
    )
  return <span className="text-subtle">{DASH}</span>
}

export function SwitchPortsTab({ d }: { d: DeviceDetail }) {
  const sw = d.switch
  if (!sw || sw.ports.length === 0)
    return (
      <Card>
        <EmptyState icon={<Network />} title="No port data yet">
          Orbit reads switch ports over SNMP through Zabbix. Check the switch's SNMP settings and that the "Orbit Switch SNMP"
          template is linked to it.
        </EmptyState>
      </Card>
    )
  const s = portSummary(sw.ports)
  const cols: Column<SwitchPort>[] = [
    { key: 'port', header: 'Port', mono: true, sort: (p) => p.index, cell: (p) => p.name },
    { key: 'alias', header: 'Description', sort: (p) => p.alias || null, cell: (p) => p.alias || <span className="text-subtle">{DASH}</span>, hideBelow: 'md' },
    {
      key: 'status',
      header: 'Status',
      sort: (p) => STATE_ORDER[portState(p)],
      cell: (p) => <StatusText status={portStatus(p)} />,
    },
    { key: 'speed', header: 'Speed', align: 'right', sort: (p) => p.speed_mbps, cell: (p) => speedLabel(p.speed_mbps) ?? DASH, hideBelow: 'lg' },
    {
      key: 'traffic',
      header: 'In / Out',
      align: 'right',
      sort: (p) => (p.rx_bps ?? 0) + (p.tx_bps ?? 0),
      cell: (p) => (p.oper_up ? `${formatBps(p.rx_bps)} ↓ / ${formatBps(p.tx_bps)} ↑` : DASH),
      hideBelow: 'md',
    },
    {
      key: 'errors',
      header: 'Errors',
      align: 'right',
      sort: (p) => portErrors(p),
      cell: (p) =>
        portErrors(p) > 0 ? (
          <span className="font-medium text-warn">{formatErrorRate(portErrors(p))}</span>
        ) : p.errors_in === null && p.errors_out === null ? (
          <span className="text-subtle">{DASH}</span>
        ) : (
          <span className="text-muted">None</span>
        ),
    },
    { key: 'device', header: 'Connected device', sort: (p) => p.connected_device?.hostname ?? (p.uplink ? '~uplink' : null), cell: (p) => <ConnectedCell p={p} /> },
  ]
  const meta = [sw.model, sw.uptime_seconds !== null ? `up ${formatDuration(sw.uptime_seconds)}` : null].filter(Boolean).join(' · ')

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="Port map" description={meta || undefined} />
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2 text-sm">
          <span className="font-medium text-text">{s.total} ports</span>
          <StatusBadge status={{ kind: 'ok', label: `${s.up} up` }} />
          <StatusBadge status={{ kind: 'unknown', label: `${s.down} down` }} />
          {s.disabled > 0 ? <StatusBadge status={{ kind: 'unknown', label: `${s.disabled} disabled` }} /> : null}
          {s.withErrors > 0 ? <StatusBadge status={{ kind: 'warn', label: `${s.withErrors} with errors` }} /> : null}
        </div>
        <ul aria-label={`Port map of ${d.hostname}`} className="grid grid-cols-[repeat(auto-fill,minmax(4.75rem,1fr))] gap-1.5 p-4">
          {sw.ports.map((p) => (
            <PortTile key={p.index} p={p} />
          ))}
        </ul>
      </Card>
      <Card>
        <CardHeader title="Ports" description="Learned MACs are matched to known devices. Ports with many MACs are uplinks." />
        <DataTable caption="Switch ports" rows={sw.ports} columns={cols} rowKey={(p) => p.index} initialSort={{ key: 'port', dir: 'asc' }} pageSize={64} />
      </Card>
    </div>
  )
}
