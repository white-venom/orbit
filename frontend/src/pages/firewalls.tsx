import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Pencil, PlugZap, Plus, ShieldCheck, Trash2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useFirewalls, useTree } from '@/lib/queries'
import { formatBps, formatDuration, formatNumber, formatPct, DASH } from '@/lib/format'
import { BRAND_LABEL } from '@/lib/firewall'
import { healthStatus, lineStatus, onlineStatus } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { Firewall, FirewallTestResult } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'
import { FirewallDialog } from './firewall-dialog'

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

/** Inline result of POST /firewalls/{id}/test: status badges with text, then the details. */
function TestResult({ r, apiSaved }: { r: FirewallTestResult; apiSaved: boolean }) {
  const api = r.api_ok
    ? { kind: 'ok' as const, label: 'API OK' }
    : apiSaved
      ? { kind: 'crit' as const, label: 'API failed' }
      : { kind: 'unknown' as const, label: 'API not set' }
  return (
    <div className="flex flex-col gap-2 rounded-md border border-border bg-surface-2 p-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-sm font-medium">Test result</span>
        <StatusBadge status={r.snmp_ok ? { kind: 'ok', label: 'SNMP OK' } : { kind: 'crit', label: 'SNMP failed' }} />
        <StatusBadge status={api} />
      </div>
      <KeyValue
        items={[
          ['Firmware', r.firmware ?? DASH, true],
          ['Model', r.model ?? DASH],
        ]}
      />
      <p className="break-words text-sm text-muted">{r.message}</p>
    </div>
  )
}

function FirewallCard({
  f,
  canManage,
  onEdit,
  onRemove,
}: {
  f: Firewall
  canManage: boolean
  onEdit: () => void
  onRemove: () => void
}) {
  const qc = useQueryClient()
  const [result, setResult] = useState<FirewallTestResult | null>(null)
  const test = useMutation({
    mutationFn: () => api.testFirewall(f.id),
    onSuccess: (r) => {
      setResult(r)
      // The test saves firmware (and model when empty) and marks the API as connected.
      void qc.invalidateQueries({ queryKey: ['firewalls'] })
    },
  })
  return (
    <Card className={cn(f.health === 'critical' && 'border-crit-dot')}>
      <CardHeader
        title={
          <span className="flex items-center gap-2">
            {f.name}
            <span className="text-xs font-normal text-subtle">
              {/* Models often carry the brand already ("FortiGate 40F"); don't repeat it. */}
              {f.model?.toLowerCase().startsWith(BRAND_LABEL[f.brand].toLowerCase()) ? f.model : `${BRAND_LABEL[f.brand]}${f.model ? ` ${f.model}` : ''}`}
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
        {canManage ? (
          <>
            {test.isError ? (
              <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
                Test failed: {test.error instanceof Error ? test.error.message : 'no answer from the server'}
              </p>
            ) : null}
            {result ? (
              <div role="status" aria-label={`Connection test of ${f.name}`}>
                <TestResult r={result} apiSaved={f.api_saved} />
              </div>
            ) : null}
            <div className="flex flex-wrap gap-2 border-t border-border pt-3">
              <Button size="sm" icon={<Pencil />} onClick={onEdit} aria-label={`Edit ${f.name}`}>
                Edit
              </Button>
              <Button
                size="sm"
                icon={<PlugZap />}
                loading={test.isPending}
                onClick={() => test.mutate()}
                aria-label={`Test connection to ${f.name}`}
              >
                Test connection
              </Button>
              <Button size="sm" variant="danger" icon={<Trash2 />} onClick={onRemove} aria-label={`Remove ${f.name}`} className="sm:ml-auto">
                Remove
              </Button>
            </div>
          </>
        ) : null}
      </CardBody>
    </Card>
  )
}

function RemoveFirewallDialog({ f, onClose }: { f: Firewall; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const m = useMutation({
    mutationFn: () => api.deleteFirewall(f.id),
    onSuccess: () => {
      toast.success(`${f.name} removed`)
      void qc.invalidateQueries({ queryKey: ['firewalls'] })
      void qc.invalidateQueries({ queryKey: ['lines'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
      onClose()
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not remove the firewall'),
  })
  const linked = f.wan.filter((w) => w.line_id !== null).length
  return (
    <ConfirmDialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Remove ${f.name}?`}
      confirmLabel="Remove firewall"
      loading={m.isPending}
      onConfirm={() => m.mutate()}
      body={
        <>
          Orbit stops showing {f.name} ({f.mgmt_ip}) and deletes its saved SNMP settings and API login.
          {linked === 1 ? ' Its line stays but is no longer linked to a firewall.' : ''}
          {linked > 1 ? ` Its ${linked} lines stay but are no longer linked to a firewall.` : ''} Nothing is changed on the firewall itself.
        </>
      }
    />
  )
}

export function FirewallsPage() {
  const q = useFirewalls()
  const tree = useTree()
  const { can } = useAuth()
  const canManage = can('devices.manage')
  const [editing, setEditing] = useState<Firewall | 'new' | null>(null)
  const [removing, setRemoving] = useState<Firewall | null>(null)
  const addButton = canManage ? (
    <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
      Add firewall
    </Button>
  ) : null
  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Firewalls"
        description="FortiGate and Sophos health, WAN links and VPN. Control actions arrive in phase 4."
        actions={
          <>
            <Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            {addButton}
          </>
        }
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
          <EmptyState icon={<ShieldCheck />} title="No firewalls added yet" action={addButton}>
            {canManage ? 'Add each FortiGate and Sophos with its management IP. The firewall prep guide lists what to set up on it first.' : undefined}
          </EmptyState>
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {q.data.items.map((f) => (
            <FirewallCard key={f.id} f={f} canManage={canManage} onEdit={() => setEditing(f)} onRemove={() => setRemoving(f)} />
          ))}
        </div>
      )}
      {editing ? (
        <FirewallDialog
          key={editing === 'new' ? 'new' : editing.id}
          firewall={editing === 'new' ? null : editing}
          firewalls={q.data?.items ?? []}
          branches={tree.data ?? []}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {removing ? <RemoveFirewallDialog f={removing} onClose={() => setRemoving(null)} /> : null}
    </div>
  )
}
