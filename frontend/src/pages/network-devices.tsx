// Network devices: the switches and routers/firewalls of the added networks. Summary chips first, one small card
// per device, details (ports, neighbours) only in the dialog that opens on click.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Network, ShieldCheck } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { DASH, formatBps, formatDuration } from '@/lib/format'
import { BRAND_LABEL } from '@/lib/firewall'
import { formatErrorRate, portErrors, portStatus, portSummary, speedLabel } from '@/lib/switch'
import {
  modelLine,
  onlineView,
  portsLine,
  uplinkLabel,
  type GatewayNotAdded,
  type InferredSwitch,
  type NetRouter,
  type NetSwitch,
} from '@/lib/network-devices'
import type { SwitchPort } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { Button, ButtonLink } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { Mono } from '@/components/domain'
import { ExportButton } from '@/components/export/export-button'
import { ConnectedCell } from './switch-ports'

const LIVE = { refetchInterval: 30_000 } as const

function Chip({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className="flex min-w-0 flex-col rounded-md border border-border bg-surface px-3 py-2">
      <span className="truncate text-xs text-muted">{label}</span>
      <span className={warn ? 'text-lg font-semibold text-warn' : 'text-lg font-semibold text-text'}>{value}</span>
    </div>
  )
}

function SwitchCard({ s, onOpen }: { s: NetSwitch; onOpen: () => void }) {
  const meta = modelLine(s.model, s.firmware)
  const uplink = uplinkLabel(s.busiest_uplink, formatBps)
  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex min-w-0 flex-col gap-1.5 rounded-md border border-border bg-surface p-3 text-left hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
    >
      <span className="flex min-w-0 items-center justify-between gap-2">
        <span className="truncate font-medium text-text">{s.name}</span>
        <StatusText status={onlineView(s.online)} />
      </span>
      <span className="truncate font-mono text-xs text-muted">{s.ip ?? DASH}</span>
      <span className="truncate text-xs text-muted">{meta ?? 'Model not read yet'}</span>
      {s.managed ? (
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          <span>{portsLine(s.ports_up, s.ports_total)}</span>
          {s.uptime_seconds !== null ? <span>up {formatDuration(s.uptime_seconds)}</span> : null}
          {uplink ? <span className="truncate">Uplink {uplink}</span> : null}
          {s.error_ports > 0 ? (
            <span className="font-medium text-warn">
              {s.error_ports} {s.error_ports === 1 ? 'port' : 'ports'} with errors
            </span>
          ) : null}
        </span>
      ) : (
        <span className="text-xs text-subtle">Unmanaged: no SNMP port data</span>
      )}
    </button>
  )
}

function RouterCard({ r }: { r: NetRouter }) {
  const meta = modelLine(r.model ?? BRAND_LABEL[r.brand], r.firmware)
  return (
    <Link
      to="/firewalls"
      className="flex min-w-0 flex-col gap-1.5 rounded-md border border-border bg-surface p-3 hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
    >
      <span className="flex min-w-0 items-center justify-between gap-2">
        <span className="truncate font-medium text-text">{r.name}</span>
        <StatusText status={onlineView(r.online)} />
      </span>
      <span className="truncate font-mono text-xs text-muted">{r.ip}</span>
      <span className="truncate text-xs text-muted">{meta}</span>
      <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
        {r.uptime_seconds !== null ? <span>up {formatDuration(r.uptime_seconds)}</span> : null}
        {r.wan_total > 0 ? (
          <span>
            {r.wan_up} / {r.wan_total} WAN up
          </span>
        ) : null}
        {r.gateway_for.length > 0 ? <span className="truncate">Gateway of {r.gateway_for.join(', ')}</span> : null}
      </span>
    </Link>
  )
}

function InferredCard({ i }: { i: InferredSwitch }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-md border border-dashed border-border-strong bg-surface p-3">
      <span className="flex items-center justify-between gap-2">
        <span className="font-medium text-text">Unmanaged switch</span>
        <StatusBadge status={{ kind: 'info', label: 'Inferred' }} />
      </span>
      <span className="truncate text-xs text-muted">
        Behind <Mono>{i.via_switch_name}</Mono> port <Mono>{i.via_port}</Mono>
      </span>
      <span className="text-xs text-muted">
        {i.mac_count} MAC addresses, {i.devices_known} known {i.devices_known === 1 ? 'device' : 'devices'}
      </span>
    </div>
  )
}

function SwitchDialog({ s, onClose }: { s: NetSwitch; onClose: () => void }) {
  const sum = portSummary(s.ports)
  const neighbours = s.ports.filter((p) => p.neighbor)
  const cols: Column<SwitchPort>[] = [
    { key: 'port', header: 'Port', mono: true, sort: (p) => p.index, cell: (p) => p.name },
    { key: 'status', header: 'Status', sort: (p) => (p.oper_up ? 0 : 1), cell: (p) => <StatusText status={portStatus(p)} /> },
    {
      key: 'speed',
      header: 'Speed',
      align: 'right',
      sort: (p) => p.speed_mbps,
      cell: (p) => speedLabel(p.speed_mbps) ?? DASH,
      hideBelow: 'md',
    },
    {
      key: 'traffic',
      header: 'In / Out',
      align: 'right',
      sort: (p) => (p.rx_bps ?? 0) + (p.tx_bps ?? 0),
      cell: (p) => (p.oper_up ? `${formatBps(p.rx_bps)} / ${formatBps(p.tx_bps)}` : DASH),
      hideBelow: 'md',
    },
    {
      key: 'errors',
      header: 'Errors',
      align: 'right',
      sort: (p) => portErrors(p),
      cell: (p) =>
        portErrors(p) > 0 ? <span className="font-medium text-warn">{formatErrorRate(portErrors(p))}</span> : <span className="text-subtle">{DASH}</span>,
    },
    { key: 'device', header: 'Connected', sort: (p) => p.connected_device?.hostname ?? (p.uplink ? '~uplink' : null), cell: (p) => <ConnectedCell p={p} /> },
  ]
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={s.name}
      description={[s.ip, modelLine(s.model, s.firmware)].filter(Boolean).join(' · ') || undefined}
      footer={
        <>
          <Link to={`/devices/${s.id}`} className="text-sm text-link hover:underline">
            Open device page
          </Link>
          <Button onClick={onClose}>Close</Button>
        </>
      }
    >
      {s.ports.length === 0 ? (
        <p className="text-sm text-muted">No port data yet. Check the switch's SNMP settings in Orbit.</p>
      ) : (
        <div className="flex min-w-0 flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium text-text">{sum.total} ports</span>
            <StatusBadge status={{ kind: 'ok', label: `${sum.up} up` }} />
            <StatusBadge status={{ kind: 'unknown', label: `${sum.down} down` }} />
            {sum.withErrors > 0 ? <StatusBadge status={{ kind: 'warn', label: `${sum.withErrors} with errors` }} /> : null}
          </div>
          <DataTable caption={`Ports of ${s.name}`} rows={s.ports} columns={cols} rowKey={(p) => p.index} initialSort={{ key: 'port', dir: 'asc' }} pageSize={12} />
          {neighbours.length > 0 ? (
            <div>
              <h3 className="mb-1 text-sm font-medium text-text">LLDP neighbours</h3>
              <ul className="flex flex-col gap-0.5 text-sm text-muted">
                {neighbours.map((p) => (
                  <li key={p.index} className="truncate">
                    <Mono>{p.name}</Mono> to <Mono className="text-text">{p.neighbor}</Mono>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      )}
    </Dialog>
  )
}

function GatewaysCard({ items, canManage }: { items: GatewayNotAdded[]; canManage: boolean }) {
  const [all, setAll] = useState(false)
  const shown = all ? items : items.slice(0, 5)
  return (
    <Card>
      <CardHeader title="Gateways not added yet" description="Addresses PCs use as their gateway that are not a known router or firewall." />
      <ul className="divide-y divide-border">
        {shown.map((g) => (
          <li key={g.ip} className="flex min-w-0 flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
            <span className="flex min-w-0 flex-col">
              <Mono className="text-text">{g.ip}</Mono>
              <span className="truncate text-xs text-muted">
                {g.devices} {g.devices === 1 ? 'PC' : 'PCs'}
                {g.networks.length ? ` · ${g.networks.join(', ')}` : ''}
              </span>
            </span>
            {canManage ? (
              <ButtonLink size="sm" to={`/firewalls?add=${encodeURIComponent(g.ip)}`}>
                Add as router
              </ButtonLink>
            ) : null}
          </li>
        ))}
      </ul>
      {items.length > 5 ? (
        <div className="border-t border-border px-4 py-2">
          <Button size="sm" variant="ghost" onClick={() => setAll((v) => !v)}>
            {all ? 'Show fewer' : `Show all ${items.length}`}
          </Button>
        </div>
      ) : null}
    </Card>
  )
}

export function NetworkDevicesPage() {
  const { can } = useAuth()
  const q = useQuery({ queryKey: ['network-devices'], queryFn: api.networkDevices, ...LIVE })
  const [open, setOpen] = useState<number | null>(null)
  const d = q.data
  const opened = d?.switches.find((s) => s.id === open) ?? null
  // "Add as router" opens the Firewalls page (needs firewalls.view) and adds there (needs devices.manage).
  const canManage = can('devices.manage') && can('firewalls.view')
  const seesRouters = can('firewalls.view')
  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Network devices"
        description="Switches and routers of your networks. Click a switch for its ports."
        actions={
          <>
            <Freshness asOf={d?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="network-devices" />
          </>
        }
      />
      {q.isError && !d ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : !d ? (
        <Skeleton className="h-48" />
      ) : (
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Chip label="Switches up / down" value={`${d.summary.switches_up} / ${d.summary.switches_down}`} warn={d.summary.switches_down > 0} />
            <Chip label="Routers up / down" value={`${d.summary.routers_up} / ${d.summary.routers_down}`} warn={d.summary.routers_down > 0} />
            <Chip label="Ports with errors" value={String(d.summary.ports_with_errors)} warn={d.summary.ports_with_errors > 0} />
            <Chip label="Unmanaged (inferred)" value={String(d.summary.unmanaged)} />
          </div>
          {!d.has_snmp_data ? (
            <Card>
              <EmptyState icon={<Network />} title="No switch port data yet">
                Orbit needs SNMP access to each switch: add the switch under Devices (Add device, type Switch) with its IP and
                the SNMP read community or SNMPv3 user.
              </EmptyState>
            </Card>
          ) : null}
          {d.switches.length > 0 ? (
            <Card>
              <CardHeader title="Switches" />
              <div className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                {d.switches.map((s) => (
                  <SwitchCard key={s.id} s={s} onOpen={() => setOpen(s.id)} />
                ))}
                {d.inferred.map((i) => (
                  <InferredCard key={`${i.via_switch_id}-${i.via_port}`} i={i} />
                ))}
              </div>
            </Card>
          ) : null}
          <Card>
            <CardHeader title="Routers and firewalls" />
            {!seesRouters ? (
              <EmptyState icon={<ShieldCheck />} title="Routers and firewalls are not shown to your account">
                They are shown to people with the right to view firewalls.
              </EmptyState>
            ) : d.routers.length > 0 ? (
              <div className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                {d.routers.map((r) => (
                  <RouterCard key={r.id} r={r} />
                ))}
              </div>
            ) : (
              <EmptyState icon={<ShieldCheck />} title="No routers or firewalls added yet">
                Add them on the Firewalls page with their management IP.
              </EmptyState>
            )}
          </Card>
          {d.gateways_not_added.length > 0 ? <GatewaysCard items={d.gateways_not_added} canManage={canManage} /> : null}
        </div>
      )}
      {opened ? <SwitchDialog s={opened} onClose={() => setOpen(null)} /> : null}
    </div>
  )
}
