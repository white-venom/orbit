import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Info, UserX } from 'lucide-react'
import { absoluteTime, DASH, formatDuration, relativeTime } from '@/lib/format'
import { sessionStatus } from '@/lib/status'
import { appName, appsSummary, formatBytesRate, formatMemMb, formatShare, sortUsersByCpu } from '@/lib/users'
import type { DeviceDetail, DeviceUser } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState } from '@/components/ui/feedback'
import { StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'

const CONNECTIONS_HINT =
  "Network connections this user's programs have open (TCP). A hint of network activity, not a speed: Windows can't measure network use per user."
const DISK_HINT = 'Bytes per second read and written by this user\'s programs (files, disks and devices), average over the last minute.'
const CPU_HINT = 'Share of the whole machine (all CPU cores), average over the last minute.'

/** Column header with a dotted underline and a tooltip that explains the term. */
function Hint({ label, hint }: { label: string; hint: string }) {
  return (
    <Tooltip content={hint}>
      <span className="underline decoration-dotted underline-offset-2">{label}</span>
    </Tooltip>
  )
}

function CpuCell({ u }: { u: DeviceUser }) {
  if (u.cpu_pct === null) return <span className="text-subtle">{DASH}</span>
  const pct = Math.min(100, Math.max(0, u.cpu_pct))
  return (
    <span className="inline-flex items-center justify-end gap-2">
      <span>{formatShare(u.cpu_pct)}</span>
      {/* Thin bar: the user's share of the whole machine. The number next to it carries the value. */}
      <span className="h-1 w-14 overflow-hidden rounded-full bg-surface-3" aria-hidden>
        <span className="block h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
      </span>
    </span>
  )
}

function AppsCell({ u }: { u: DeviceUser }) {
  if (u.top_apps.length === 0) return <span className="text-subtle">{DASH}</span>
  const { names, rest } = appsSummary(u.top_apps)
  return (
    <Tooltip
      content={
        <ul className="flex flex-col gap-0.5">
          {u.top_apps.map((a) => (
            <li key={a.name} className="flex justify-between gap-3">
              <span className="font-medium">
                {appName(a.name)}
                {a.count > 1 ? <span className="text-subtle"> ×{a.count}</span> : null}
              </span>
              <span className="text-muted">
                CPU {formatShare(a.cpu_pct)} · {formatMemMb(a.mem_mb)}
              </span>
            </li>
          ))}
        </ul>
      }
    >
      <span className="block truncate">
        {names.join(', ')}
        {rest > 0 ? <span className="text-subtle"> +{rest}</span> : null}
      </span>
    </Tooltip>
  )
}

function FromCell({ u }: { u: DeviceUser }) {
  if (!u.client_name) return <span className="text-subtle">At this machine</span>
  const where = [u.client_branch_name, u.client_room_name].filter(Boolean).join(' → ')
  const hint = [where, u.client_ip].filter(Boolean).join(' · ')
  const name = u.client_device_id ? (
    <Link to={`/devices/${u.client_device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
      {u.client_name}
    </Link>
  ) : (
    <span className="font-mono text-[12.5px]">{u.client_name}</span>
  )
  return hint ? <Tooltip content={hint}>{name}</Tooltip> : name
}

export function UsersTab({ d }: { d: DeviceDetail }) {
  const [now] = useState(() => Date.now())
  const totals = d.users_totals ?? null
  const users = sortUsersByCpu(d.users ?? [])
  const showGpu = totals?.gpu_available === true

  const cols: Column<DeviceUser>[] = [
    {
      key: 'user',
      header: 'User',
      sort: (u) => u.username.toLowerCase(),
      cell: (u) => (
        <Tooltip content={u.domain ? `${u.domain}\\${u.username} · session ${u.session_id}` : `Session ${u.session_id}`}>
          <span className="font-medium">{u.username}</span>
        </Tooltip>
      ),
    },
    { key: 'state', header: 'State', sort: (u) => u.state, cell: (u) => <StatusText status={sessionStatus[u.state]} /> },
    { key: 'from', header: 'From', sort: (u) => u.client_name ?? '', cell: (u) => <FromCell u={u} />, hideBelow: 'xl' },
    {
      key: 'since',
      header: 'Since',
      align: 'right',
      sort: (u) => (u.logon_at ? Date.parse(u.logon_at) : null),
      cell: (u) =>
        u.logon_at ? (
          <Tooltip content={`Logged in ${absoluteTime(u.logon_at)}`}>
            <span className="text-muted">{formatDuration((now - Date.parse(u.logon_at)) / 1000)}</span>
          </Tooltip>
        ) : (
          DASH
        ),
      hideBelow: 'md',
    },
    {
      key: 'idle',
      header: 'Idle',
      align: 'right',
      sort: (u) => u.idle_seconds,
      cell: (u) => <span className="text-muted">{formatDuration(u.idle_seconds)}</span>,
      hideBelow: 'lg',
    },
    {
      key: 'cpu',
      header: <Hint label="CPU" hint={CPU_HINT} />,
      align: 'right',
      sort: (u) => u.cpu_pct,
      cell: (u) => <CpuCell u={u} />,
    },
    {
      key: 'ram',
      header: 'RAM',
      align: 'right',
      sort: (u) => u.mem_mb,
      cell: (u) => (
        <span>
          {formatMemMb(u.mem_mb)}
          {u.mem_pct !== null ? <span className="text-subtle"> · {formatShare(u.mem_pct)}</span> : null}
        </span>
      ),
    },
    {
      key: 'disk',
      header: <Hint label="Disk read / write" hint={DISK_HINT} />,
      align: 'right',
      sort: (u) => (u.disk_read_bps === null && u.disk_write_bps === null ? null : (u.disk_read_bps ?? 0) + (u.disk_write_bps ?? 0)),
      cell: (u) => (
        <span className="text-muted">
          {formatBytesRate(u.disk_read_bps)} <span className="text-subtle">/</span> {formatBytesRate(u.disk_write_bps)}
        </span>
      ),
      hideBelow: 'xl',
    },
    ...(showGpu
      ? [
          {
            key: 'gpu',
            header: 'GPU',
            align: 'right' as const,
            sort: (u: DeviceUser) => u.gpu_pct,
            cell: (u: DeviceUser) => <span className="text-muted">{formatShare(u.gpu_pct)}</span>,
            hideBelow: 'xl' as const,
          },
        ]
      : []),
    {
      key: 'conns',
      header: <Hint label="Open connections" hint={CONNECTIONS_HINT} />,
      align: 'right',
      sort: (u) => u.connections,
      cell: (u) => <span className="text-muted">{u.connections ?? DASH}</span>,
      hideBelow: 'lg',
    },
    { key: 'apps', header: 'Top apps', cell: (u) => <AppsCell u={u} />, className: 'max-w-[260px]', hideBelow: 'md' },
  ]

  let body: ReactNode
  if (totals === null) {
    body = (
      <EmptyState icon={<Info />} title="No user data yet">
        {d.online === 'offline'
          ? 'This device is offline. Logged-in users show up again when it is back.'
          : 'The Orbit agent reports who is logged in every minute. It has not reported yet (just installed, or an older agent).'}
      </EmptyState>
    )
  } else if (users.length === 0) {
    body = (
      <EmptyState icon={<UserX />} title="No one is logged in">
        Nobody is signed in on this machine right now.
      </EmptyState>
    )
  } else {
    body = (
      <>
        <DataTable caption="Logged-in users" rows={users} columns={cols} rowKey={(u) => u.session_id} initialSort={{ key: 'cpu', dir: 'desc' }} />
        <p className="border-t border-border px-4 py-2 text-xs text-subtle">
          CPU and RAM are shares of the whole machine; CPU, disk and GPU are averages over the last minute. Open connections
          is a hint of network activity, not a speed: Windows can&apos;t measure network use per user.
        </p>
      </>
    )
  }

  const sumCpu = users.reduce((s, u) => s + (u.cpu_pct ?? 0), 0)
  const sumMem = users.reduce((s, u) => s + (u.mem_mb ?? 0), 0)
  const machine = totals
    ? [
        totals.cpu_count ? `${totals.cpu_count} CPUs` : null,
        totals.mem_total_mb ? `${formatMemMb(totals.mem_total_mb)} RAM` : null,
        totals.collected_at ? `measured ${relativeTime(totals.collected_at)}` : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : null

  return (
    <Card>
      <CardHeader
        title="Logged-in users"
        description={totals ? `${users.length} logged in${machine ? ` · ${machine}` : ''}` : undefined}
        actions={
          users.length > 0 ? (
            <span className="text-xs text-muted max-sm:hidden">
              All users: CPU {formatShare(sumCpu)} · RAM {formatMemMb(sumMem)}
            </span>
          ) : undefined
        }
      />
      {body}
    </Card>
  )
}
