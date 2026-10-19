import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Info, UserX } from 'lucide-react'
import { absoluteTime, DASH, formatDuration, relativeTime } from '@/lib/format'
import { sessionStatus } from '@/lib/status'
import { appItems, formatBytesRate, formatMemMb, formatShare, lockedView, measuredOver, sessionTimeText, sortUsersByCpu, sumKnown } from '@/lib/users'
import { clientPlaceText, noClientText } from '@/lib/rdp-hosts'
import { screensText } from '@/lib/pc-data'
import type { DeviceDetail, DeviceUser } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState } from '@/components/ui/feedback'
import { StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { OverflowList } from '@/components/overflow-list'

const CONNECTIONS_HINT =
  "Network connections this user's programs have open (TCP). A hint of network activity, not a speed: Windows can't measure network use per user."

/** Column header with a dotted underline and a tooltip that explains the term. */
function Hint({ label, hint }: { label: string; hint: string }) {
  return (
    <Tooltip content={hint}>
      <span className="underline decoration-dotted underline-offset-2">{label}</span>
    </Tooltip>
  )
}

/** A value with a small second line under it (keeps the table narrow enough for a 1440 px screen). */
function Stack({ main, sub }: { main: ReactNode; sub?: ReactNode }) {
  return (
    <span className="flex flex-col leading-tight">
      <span>{main}</span>
      {sub ? <span className="text-xs text-subtle">{sub}</span> : null}
    </span>
  )
}

function CpuCell({ u }: { u: DeviceUser }) {
  if (u.cpu_pct === null) return <span className="text-subtle">{DASH}</span>
  const pct = Math.min(100, Math.max(0, u.cpu_pct))
  return (
    <span className="inline-flex items-center justify-end gap-2">
      <span>{formatShare(u.cpu_pct)}</span>
      {/* Thin bar: the user's share of the whole machine. The number next to it carries the value. */}
      <span className="h-1 w-10 overflow-hidden rounded-full bg-surface-3" aria-hidden>
        <span className="block h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
      </span>
    </span>
  )
}

function AppsCell({ u }: { u: DeviceUser }) {
  return (
    <OverflowList
      items={appItems(u.top_apps)}
      shown={2}
      noun={['app', 'apps']}
      title={`Top apps of ${u.username}`}
      empty={<span className="text-subtle">None reported</span>}
    />
  )
}

function FromCell({ u }: { u: DeviceUser }) {
  // No client name: someone at this machine, or a disconnected session that lost its client (same words as sessions).
  if (!u.client_name) return <span className="text-subtle">{noClientText(u)}</span>
  const where = [u.client_branch_name, u.client_room_name].filter(Boolean).join(' → ')
  const name = u.client_device_id ? (
    <Link to={`/devices/${u.client_device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
      {u.client_name}
    </Link>
  ) : (
    <span className="font-mono text-[12.5px]">{u.client_name}</span>
  )
  // Where the client PC sits is shown, not hidden in a tooltip; the IP stays an extra on hover.
  return <Stack main={u.client_ip ? <Tooltip content={u.client_ip}>{name}</Tooltip> : name} sub={where || clientPlaceText(u)} />
}

export function UsersTab({ d }: { d: DeviceDetail }) {
  const [now] = useState(() => Date.now())
  const totals = d.users_totals ?? null
  const users = sortUsersByCpu(d.users ?? [])
  const showGpu = totals?.gpu_available === true
  const over = measuredOver(totals?.cpu_window_s)

  const cols: Column<DeviceUser>[] = [
    {
      key: 'user',
      header: 'User',
      sort: (u) => u.username.toLowerCase(),
      cell: (u) => (
        <>
          <Stack
            main={
              <span className="inline-flex items-center gap-1.5">
                <Tooltip content={u.domain ? `${u.domain}\\${u.username} · session ${u.session_id}` : `Session ${u.session_id}`}>
                  <span className="font-medium">{u.username}</span>
                </Tooltip>
                {/* Agent 0.3.0: this session's helper is older than the agent (or missing) until the user signs out
                    once. A small dot with the reason on hover; one summary line sits above the table. */}
                {u.helper_note ? (
                  <Tooltip
                    content={`${u.helper_note} (${u.helper_version ? `session helper ${u.helper_version}` : 'no session helper version reported'})`}
                  >
                    <span role="img" tabIndex={0} aria-label={u.helper_note} className="inline-block size-2 shrink-0 rounded-full bg-warn" />
                  </Tooltip>
                ) : null}
              </span>
            }
            sub={
              u.logon_at ? (
                <Tooltip content={`Logged in ${absoluteTime(u.logon_at)}`}>
                  <span>since {formatDuration((now - Date.parse(u.logon_at)) / 1000)}</span>
                </Tooltip>
              ) : null
            }
          />
        </>
      ),
    },
    {
      key: 'state',
      header: 'State',
      sort: (u) => u.state,
      cell: (u) => {
        // A locked screen (Windows lock / unlock events, at once through Orbit Live) says so, with since when.
        const locked = lockedView(u, now)
        if (locked) {
          return (
            <Tooltip content={u.locked_at ? `Screen locked ${absoluteTime(u.locked_at)}` : ''}>
              <span>
                <Stack main={<StatusText status={locked.status} />} sub={locked.since} />
              </span>
            </Tooltip>
          )
        }
        // Request 108: "Connected for ..." (active / idle) or "Last used ..." (disconnected), then the idle time.
        // One per line: "Connected for 10h 28m · idle 13s" on one line made the table scroll sideways at 1440 px
        // later in the day.
        const parts = [sessionTimeText(u), u.idle_seconds !== null ? `idle ${formatDuration(u.idle_seconds)}` : null].filter(Boolean)
        const sub = parts.length ? parts.map((p) => <span key={p} className="block">{p}</span>) : null
        return <Stack main={<StatusText status={sessionStatus[u.state]} />} sub={sub} />
      },
    },
    { key: 'from', header: 'From', sort: (u) => u.client_name ?? '', cell: (u) => <FromCell u={u} />, hideBelow: 'xl' },
    {
      key: 'cpu',
      header: <Hint label="CPU" hint={`Share of the whole machine (all CPU cores), average over ${over}.`} />,
      align: 'right',
      sort: (u) => u.cpu_pct,
      cell: (u) => <CpuCell u={u} />,
    },
    {
      key: 'ram',
      header: 'RAM',
      align: 'right',
      sort: (u) => u.mem_mb,
      cell: (u) => <Stack main={formatMemMb(u.mem_mb)} sub={u.mem_pct !== null ? formatShare(u.mem_pct) : null} />,
    },
    {
      key: 'disk',
      header: (
        <Hint
          label="Disk read / write"
          hint={`Bytes per second read and written by this user's programs (files, disks and devices), average over ${over}.`}
        />
      ),
      align: 'right',
      sort: (u) => (u.disk_read_bps === null && u.disk_write_bps === null ? null : (u.disk_read_bps ?? 0) + (u.disk_write_bps ?? 0)),
      cell: (u) =>
        u.disk_read_bps === null && u.disk_write_bps === null ? (
          <span className="text-subtle">{DASH}</span>
        ) : (
          <Stack main={<span className="text-muted">{formatBytesRate(u.disk_read_bps)} read</span>} sub={`${formatBytesRate(u.disk_write_bps)} write`} />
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
      header: <Hint label="Connections" hint={CONNECTIONS_HINT} />,
      align: 'right',
      sort: (u) => u.connections,
      cell: (u) => <span className="text-muted">{u.connections ?? DASH}</span>,
      hideBelow: 'lg',
    },
    {
      key: 'screens',
      header: 'Screens',
      sort: (u) => u.screens?.length ?? null,
      cell: (u) => {
        const text = screensText(u.screens)
        return text ? <span className="block max-w-[160px] whitespace-normal text-xs text-muted">{text}</span> : <span className="text-subtle">{DASH}</span>
      },
      hideBelow: 'lg',
    },
    { key: 'apps', header: 'Top apps', cell: (u) => <AppsCell u={u} />, className: 'max-w-[200px]', hideBelow: 'md' },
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
    const oldHelpers = users.filter((u) => u.helper_note).length
    body = (
      <>
        {oldHelpers > 0 ? (
          <p className="flex items-center gap-2 border-b border-border px-4 py-2 text-xs text-subtle">
            <span aria-hidden className="inline-block size-2 shrink-0 rounded-full bg-warn" />
            {oldHelpers === 1 ? '1 user runs' : `${oldHelpers} users run`} an older session helper: work hours may be missing
            until they sign out once.
          </p>
        ) : null}
        <DataTable caption="Logged-in users" rows={users} columns={cols} rowKey={(u) => u.session_id} initialSort={{ key: 'cpu', dir: 'desc' }} />
        <p className="border-t border-border px-4 py-2 text-xs text-subtle">
          CPU and RAM are shares of the whole machine; CPU, disk and GPU are averages over {over}. Connections is a hint
          of network activity, not a speed: Windows can&apos;t measure network use per user.
          {users.every((u) => u.cpu_pct === null)
            ? ' CPU, disk and GPU are not measured yet: the agent needs one more report (about a minute).'
            : null}
        </p>
      </>
    )
  }

  // Sum only what was measured: all "—" must not add up to "CPU 0.0%".
  const sumCpu = sumKnown(users.map((u) => u.cpu_pct))
  const sumMem = sumKnown(users.map((u) => u.mem_mb))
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
              All users: {sumCpu !== null ? `CPU ${formatShare(sumCpu)}` : 'CPU not measured yet'}
              {sumMem !== null ? ` · RAM ${formatMemMb(sumMem)}` : ''}
            </span>
          ) : undefined
        }
      />
      {body}
    </Card>
  )
}
