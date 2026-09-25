import { Check, X } from 'lucide-react'
import { useFirewalls } from '@/lib/queries'
import { formatBps, formatDuration, formatNumber, formatPct, DASH } from '@/lib/format'
import { healthStatus, lineStatus, onlineStatus } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { Firewall } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { Mono } from '@/components/domain'

function Meter({ label, pct }: { label: string; pct: number | null }) {
  const kind = pct === null ? 'bg-surface-3' : pct >= 90 ? 'bg-crit-dot' : pct >= 75 ? 'bg-warn-dot' : 'bg-primary'
  return (
    <div className="flex flex-col gap-1">
      <div className="flex justify-between text-xs">
        <span className="text-muted">{label}</span>
        <span>{formatPct(pct)}</span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-surface-3"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct ?? undefined}
      >
        <div className={cn('h-full rounded-full', kind)} style={{ width: `${pct ?? 0}%` }} />
      </div>
    </div>
  )
}

function Conn({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className={cn('inline-flex items-center gap-1 text-xs', ok ? 'text-ok' : 'text-crit')}>
      {ok ? <Check className="size-3.5" aria-hidden /> : <X className="size-3.5" aria-hidden />}
      {label}
    </span>
  )
}

function FirewallCard({ f }: { f: Firewall }) {
  return (
    <Card className={cn(f.health === 'critical' && 'border-crit-dot')}>
      <CardHeader
        title={
          <span className="flex items-center gap-2">
            {f.name}
            <span className="text-xs font-normal text-subtle">
              {f.brand === 'fortigate' ? 'FortiGate' : 'Sophos'}
              {f.model ? ` ${f.model}` : ''}
            </span>
          </span>
        }
        description={
          <>
            <Mono>{f.mgmt_ip}</Mono>
            {f.branch_name ? ` · ${f.branch_name}` : ''}
            {f.firmware ? ` · ${f.firmware}` : ''}
          </>
        }
        actions={
          <div className="flex gap-1.5">
            <StatusBadge status={onlineStatus[f.online]} />
            <StatusBadge status={healthStatus[f.health]} />
          </div>
        }
      />
      <CardBody className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-4">
          <Meter label="CPU" pct={f.cpu_pct} />
          <Meter label="Memory" pct={f.mem_pct} />
        </div>
        <KeyValue
          items={[
            ['Sessions', formatNumber(f.sessions)],
            ['Uptime', formatDuration(f.uptime_seconds)],
            ['Threats blocked (24h)', formatNumber(f.threats_24h)],
            [
              'Connection',
              <span key="c" className="flex gap-3">
                <Conn ok={f.snmp_connected} label="SNMP" />
                <Conn ok={f.api_connected} label="API" />
              </span>,
            ],
          ]}
        />
        <div>
          <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.04em] text-muted">WAN links</h3>
          {f.wan.length === 0 ? (
            <p className="text-sm text-subtle">{DASH}</p>
          ) : (
            <table className="w-full text-sm">
              <tbody>
                {f.wan.map((w) => (
                  <tr key={w.name} className="border-b border-border last:border-0">
                    <td className="py-1.5 font-mono text-[12.5px]">{w.name}</td>
                    <td className="py-1.5">
                      <StatusText status={lineStatus[w.state]} />
                    </td>
                    <td className="py-1.5 text-right text-muted">
                      {formatBps(w.rx_bps)} ↓ / {formatBps(w.tx_bps)} ↑
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        {f.vpn_tunnels.length > 0 ? (
          <div>
            <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.04em] text-muted">
              VPN tunnels · {f.vpn_tunnels.filter((t) => t.up).length}/{f.vpn_tunnels.length} up
            </h3>
            <div className="flex flex-wrap gap-1.5">
              {f.vpn_tunnels.map((t) => (
                <StatusBadge key={t.name} status={{ kind: t.up ? 'ok' : 'crit', label: t.name }} />
              ))}
            </div>
          </div>
        ) : null}
      </CardBody>
    </Card>
  )
}

export function FirewallsPage() {
  const q = useFirewalls()
  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Firewalls"
        description="FortiGate aur Sophos — health, WAN links, VPN. Control (block IP, rules) Phase 4 mein."
        actions={<Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />}
      />
      {q.isError && !q.data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : !q.data ? (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-80" />
          ))}
        </div>
      ) : q.data.items.length === 0 ? (
        <Card>
          <EmptyState title="Abhi koi firewall add nahi hai" />
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {q.data.items.map((f) => (
            <FirewallCard key={f.id} f={f} />
          ))}
        </div>
      )}
    </div>
  )
}
