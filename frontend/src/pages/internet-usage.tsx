// Internet usage (Network → Internet usage): top sites and top devices from the firewalls' traffic logs, plus the
// biggest data users by their network cards (agent counters). API: GET /sites, GET /usage/top.
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { formatBytes, RANGE_LABEL, type SiteRange, type TopSource, type TopUser } from '@/lib/data-usage'
import { DASH } from '@/lib/format'
import { PcName } from '@/components/pc-name'
import { deviceTypeLabel } from '@/lib/status'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { DownUp, FleetSitesTable, HelpPopover, RangeSwitch, SitesSetupState } from '@/components/data-usage'
import { PurposeSplit } from '@/components/purpose-split'
import { ExportButton } from '@/components/export/export-button'
import { DATA_USED_HINT } from '@/lib/data-usage'
import { SITE_RANGES, useFleetSites, useTopDataUsers } from '@/lib/data-usage-queries'

const where = (b: string | null, r: string | null) => (b ? `${b}${r ? ` → ${r}` : ''}` : null)

/** The device's hostname as a real link to its Network tab (open in a new tab, keyboard, screen readers). */
function DeviceLink({ id, hostname, user }: { id: number; hostname: string; user?: string | null }) {
  return (
    <PcName name={hostname} user={user}>
    <Link
      to={`/devices/${id}?tab=network`}
      // The row opens the same page on click: don't navigate twice.
      onClick={(e) => e.stopPropagation()}
      className="font-mono text-[12.5px] font-medium text-link hover:underline"
    >
      {hostname}
    </Link>
    </PcName>
  )
}

export function InternetUsagePage() {
  const [range, setRange] = useState<SiteRange>('today')
  const navigate = useNavigate()
  const sites = useFleetSites(range, 25)
  // PCs only: servers carry everyone's traffic (Remote Desktop, market data) and would fill the list.
  const users = useTopDataUsers(range, 'pcs', 20)
  const s = sites.data

  const sourceCols: Column<TopSource>[] = [
    {
      key: 'device',
      header: 'Device',
      sticky: true,
      sort: (x) => x.hostname ?? x.ip,
      cell: (x) =>
        x.device_id ? (
          <DeviceLink id={x.device_id} hostname={x.hostname ?? x.ip ?? `#${x.device_id}`} user={x.user_name} />
        ) : (
          <span className="flex flex-col">
            <span className="font-mono text-[12.5px] text-muted">{x.ip}</span>
            <span className="text-xs text-subtle">No device in Orbit has this IP</span>
          </span>
        ),
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (x) => where(x.branch_name, x.room_name),
      cell: (x) => <span className="text-muted">{where(x.branch_name, x.room_name) ?? '—'}</span>,
      hideBelow: 'md',
    },
    { key: 'rx', header: 'Download', align: 'right', sortDescFirst: true, sort: (x) => x.rx_bytes, cell: (x) => formatBytes(x.rx_bytes) },
    {
      key: 'tx',
      header: 'Upload',
      align: 'right',
      sortDescFirst: true,
      sort: (x) => x.tx_bytes,
      cell: (x) => <span className="text-muted">{formatBytes(x.tx_bytes)}</span>,
    },
    {
      key: 'sessions',
      header: 'Connections',
      align: 'right',
      sortDescFirst: true,
      sort: (x) => x.sessions,
      cell: (x) => <span className="tabular-nums text-muted">{x.sessions.toLocaleString('en-IN')}</span>,
      hideBelow: 'md',
    },
  ]

  const userCols: Column<TopUser>[] = [
    {
      key: 'device',
      header: 'Device',
      sticky: true,
      sort: (u) => u.hostname,
      cell: (u) => (
        <span className="flex flex-col items-start">
          <DeviceLink id={u.device_id} hostname={u.hostname} user={u.user_name} />
          <span className="text-xs text-subtle">{deviceTypeLabel[u.type]}</span>
        </span>
      ),
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (u) => where(u.branch_name, u.room_name),
      cell: (u) => <span className="text-muted">{where(u.branch_name, u.room_name) ?? '—'}</span>,
      hideBelow: 'lg',
    },
    {
      key: 'total',
      header: 'Data used',
      align: 'right',
      sortDescFirst: true,
      sort: (u) => u.rx_bytes + u.tx_bytes,
      cell: (u) => <DownUp t={u} />,
    },
    {
      key: 'split',
      header: 'By network',
      // Wraps between purposes (each "Name: amount" stays on one line), so a long split never widens the table.
      className: 'whitespace-normal',
      cell: (u) => <PurposeSplit purposes={u.purposes} empty={<span className="text-subtle">{DASH}</span>} className="text-muted" />,
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Internet usage"
        description="Which sites and devices use the most data. Sites come from the firewalls' traffic logs."
        actions={
          <>
            <Freshness
              asOf={s?.as_of}
              onRefresh={() => {
                void sites.refetch()
                void users.refetch()
              }}
              refreshing={sites.isFetching}
            />
            <ExportButton page="usage" params={{ range }} />
            <RangeSwitch label="Period" value={range} onChange={setRange} options={SITE_RANGES} />
          </>
        }
      />

      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader
            title="Top sites"
            description={
              s && s.source !== 'none'
                ? `${RANGE_LABEL[range]} through the firewalls: ${formatBytes(s.total.rx_bytes)} down, ${formatBytes(s.total.tx_bytes)} up`
                : 'From the firewalls\' traffic logs'
            }
            actions={
              <HelpPopover title="Where this comes from">
                The firewalls log every connection with its bytes and, usually, the site's name. Orbit adds them up per device,
                day and site. Traffic that never passes a firewall (inside one LAN) is not in it.
              </HelpPopover>
            }
          />
          {sites.isError && !s ? (
            <ErrorState error={sites.error} onRetry={() => void sites.refetch()} />
          ) : s?.source === 'none' ? (
            <SitesSetupState />
          ) : (
            <>
              <FleetSitesTable items={s?.items} loading={!s} />
              {s && s.more > 0 ? (
                <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                  {s.more} smaller sites are not listed (included in the totals).
                </p>
              ) : null}
            </>
          )}
        </Card>

        <div className="grid grid-cols-1 gap-4 2xl:grid-cols-2">
          <Card className="min-w-0">
            <CardHeader title="Top devices on the internet" description="By the firewall logs: internet traffic only" />
            {s?.source === 'none' ? (
              <EmptyState title="No firewall traffic logs yet">Connect a firewall and turn on traffic logging first.</EmptyState>
            ) : (
              <DataTable
                caption="Top devices on the internet"
                rows={s?.top_devices}
                loading={!s}
                columns={sourceCols}
                rowKey={(x) => `${x.device_id ?? 0}-${x.ip ?? ''}`}
                onRowClick={(x) => (x.device_id ? navigate(`/devices/${x.device_id}?tab=network`) : undefined)}
                rowLinked
                initialSort={{ key: 'rx', dir: 'desc' }}
                empty={<EmptyState title="No internet traffic in this period" />}
              />
            )}
          </Card>

          <Card className="min-w-0">
            <CardHeader
              title="Top data users"
              description="PCs by their network cards: all traffic, office and trading included"
              actions={<HelpPopover title="What is counted">{DATA_USED_HINT}</HelpPopover>}
            />
            {users.isError && !users.data ? (
              <ErrorState error={users.error} onRetry={() => void users.refetch()} />
            ) : (
              <DataTable
                caption="Top data users by network cards"
                rows={users.data?.items}
                loading={!users.data}
                columns={userCols}
                rowKey={(u) => u.device_id}
                onRowClick={(u) => navigate(`/devices/${u.device_id}?tab=network`)}
                rowLinked
                initialSort={{ key: 'total', dir: 'desc' }}
                empty={
                  <EmptyState title="No numbers yet">
                    Orbit adds up each device's network cards every 15 minutes from the Orbit agent data.
                  </EmptyState>
                }
              />
            )}
            <p className="border-t border-border px-4 py-2 text-xs text-subtle">
              Sorted list of every device: <Link to="/devices?sort=data_today" className="font-medium text-link hover:underline">Devices → Data today</Link>
            </p>
          </Card>
        </div>
      </div>
    </div>
  )
}
