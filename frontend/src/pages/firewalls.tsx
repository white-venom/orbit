import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Info, Minus, Pencil, PlugZap, Plus, ShieldCheck, Trash2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useFirewalls, useTree } from '@/lib/queries'
import { formatBps, formatDuration, formatNumber, formatPct, DASH } from '@/lib/format'
import {
  BRAND_LABEL,
  CONNECT_GUIDE,
  CONNECT_STEPS,
  connectionView,
  firewallHasNoData,
  intakeSummary,
  testResultLines,
} from '@/lib/firewall'
import { healthStatus, lineStatus, onlineStatus } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { Firewall, FirewallTestResult, LogIntake } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { Popover } from '@/components/ui/popover'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'
import { ExportButton } from '@/components/export/export-button'
import { DoorPanel } from '@/components/door-panel'
import { FirewallPanelButton } from '@/components/firewall-panel'
import { FirewallDialog } from './firewall-dialog'

function Meter({ label, pct }: { label: string; pct: number | null }) {
  const kind = pct === null ? 'bg-surface-3' : pct >= 90 ? 'bg-crit-dot' : pct >= 75 ? 'bg-warn-dot' : 'bg-primary'
  return (
    <div className="flex flex-col gap-1">
      <div className="flex justify-between text-xs">
        <span className="text-muted">{label}</span>
        <span>{formatPct(pct)}</span>
      </div>
      {/* A meter needs a value: with no data yet the bar is decoration and the text above says "—". */}
      <div
        className="h-1.5 overflow-hidden rounded-full bg-surface-3"
        {...(pct === null
          ? { 'aria-hidden': true }
          : { role: 'meter', 'aria-label': label, 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': pct })}
      >
        <div className={cn('h-full rounded-full', kind)} style={{ width: `${pct ?? 0}%` }} />
      </div>
    </div>
  )
}

/**
 * Connection state in words, and under a failure the reason with what to ask the firewall team for.
 * "Not set up" and "not tested yet" are neutral: a red cross there would look like a fault.
 */
function Conn({ f, part }: { f: Firewall; part: 'snmp' | 'api' }) {
  const v = connectionView(f, part)
  const Icon = v.kind === 'ok' ? Check : v.kind === 'fail' ? X : Minus
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span className={cn('inline-flex items-center gap-1 text-xs', v.kind === 'ok' ? 'text-ok' : v.kind === 'fail' ? 'text-crit' : 'text-subtle')}>
        <Icon className="size-3.5 shrink-0" aria-hidden />
        {v.label}
      </span>
      {v.reason ? <span className="break-words text-xs text-muted">{v.reason}</span> : null}
    </div>
  )
}

/** Inline result of POST /firewalls/{id}/test: status badges with text, then one line per part. */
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
      {testResultLines(r).map((line) => (
        <p key={line.label ?? 'all'} className="break-words text-sm text-muted">
          {line.label ? <span className="font-medium text-text">{line.label}: </span> : null}
          {line.text}
        </p>
      ))}
    </div>
  )
}

/** "No data yet" in words, with the short setup steps in a popover (click / tap / keyboard). */
function NoDataHint({ f }: { f: Firewall }) {
  return (
    <div className="flex flex-wrap items-start gap-x-2 gap-y-1 rounded-md bg-surface-2 px-3 py-2 text-sm">
      <Info className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
      <p className="min-w-0 flex-1 text-muted">
        No data from this firewall yet. Orbit reads its stats over SNMPv3 through Zabbix: SNMP must be set up on the
        firewall and its SNMPv3 user saved here (Orbit then adds the firewall to Zabbix).
      </p>
      <Popover
        title={`How to connect ${f.name}`}
        align="end"
        className="w-96"
        trigger={
          <button type="button" className="shrink-0 text-sm font-medium text-link hover:underline">
            How to connect
          </button>
        }
      >
        <div className="flex flex-col gap-2 px-3 py-2">
          <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-sm">
            {CONNECT_STEPS[f.brand].map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ol>
          <p className="text-xs text-muted">
            IT has the full steps with the exact commands in {CONNECT_GUIDE}.
          </p>
        </div>
      </Popover>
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
  const noSnmp = f.snmp_connected ? 'Not reported yet' : 'No SNMP data yet'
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
        {firewallHasNoData(f) ? <NoDataHint f={f} /> : null}
        <div className="grid grid-cols-2 gap-4">
          <Meter label="CPU" pct={f.cpu_pct} />
          <Meter label="Memory" pct={f.mem_pct} />
        </div>
        <KeyValue
          items={[
            ['Sessions', f.sessions !== null ? formatNumber(f.sessions) : <span className="text-subtle">{noSnmp}</span>],
            ['Uptime', f.uptime_seconds !== null ? formatDuration(f.uptime_seconds) : <span className="text-subtle">{noSnmp}</span>],
            [
              'Threats blocked (24h)',
              f.threats_24h !== null ? (
                formatNumber(f.threats_24h)
              ) : (
                <span className="text-subtle">No logs received yet (the firewall sends them by syslog)</span>
              ),
            ],
            [
              'Connection',
              <div key="c" className="flex min-w-0 flex-col gap-1.5">
                <Conn f={f} part="snmp" />
                <Conn f={f} part="api" />
              </div>,
            ],
          ]}
        />
        <div>
          <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.04em] text-muted">Internet lines (WAN ports)</h3>
          {f.wan.length === 0 ? (
            <p className="text-sm text-subtle">
              No internet line is linked to this firewall.{canManage ? ' Use Edit → WAN ports to link one.' : ''}
            </p>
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
        {/* Request 53: read live from the firewall's API (read-only login; without one the panel says what to do).
            For managers it sits in the one action row below. */}
        {canManage ? null : (
          <div>
            <FirewallPanelButton fwId={f.id} name={f.name} />
          </div>
        )}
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
              <FirewallPanelButton fwId={f.id} name={f.name} />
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

/** What the log receivers took in and dropped (security review C6): a warning when their limits dropped anything. */
function LogIntakeBanner({ intake }: { intake: LogIntake }) {
  const { lost, parts } = intakeSummary(intake)
  return (
    <Banner kind={lost > 0 ? 'warn' : 'info'} title={`Log intake, last ${intake.window_hours} hours`} className="mb-4">
      {parts.join('. ')}.
      {lost > 0
        ? " Over the rate limit means a sender passed 1,000 syslog messages a second (3,000 for all firewalls together) or 600 traps a minute; those are not kept. Check the firewall's log settings, or who else sends to Orbit."
        : null}
    </Banner>
  )
}

export function FirewallsPage() {
  const q = useFirewalls()
  const tree = useTree()
  const { can } = useAuth()
  const canManage = can('devices.manage')
  // "Add as router" on Network devices links here with ?add=<gateway IP>.
  const [params, setParams] = useSearchParams()
  const addIp = canManage ? params.get('add') : null
  const [editing, setEditing] = useState<Firewall | 'new' | null>(addIp ? 'new' : null)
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
        description="FortiGate and Sophos health, internet lines (WAN ports) and VPN. Firewall control is coming in a later update."
        actions={
          <>
            <Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="firewalls" />
            {addButton}
          </>
        }
      />
      {q.data?.intake ? <LogIntakeBanner intake={q.data.intake} /> : null}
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
            {canManage ? (
              <>
                Add each FortiGate and Sophos with its management IP. First ask IT to set up SNMPv3 (and, if you like, a
                read-only API user) on the firewall, as in {CONNECT_GUIDE}.
              </>
            ) : undefined}
          </EmptyState>
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {q.data.items.map((f) => (
            <FirewallCard key={f.id} f={f} canManage={canManage} onEdit={() => setEditing(f)} onRemove={() => setRemoving(f)} />
          ))}
        </div>
      )}
      {/* The outside door (request 71): PCs on other networks through one forwarded port. */}
      <DoorPanel />
      {editing ? (
        <FirewallDialog
          key={editing === 'new' ? 'new' : editing.id}
          firewall={editing === 'new' ? null : editing}
          firewalls={q.data?.items ?? []}
          branches={tree.data ?? []}
          initialIp={editing === 'new' && addIp ? addIp : undefined}
          onClose={() => {
            setEditing(null)
            if (params.has('add')) setParams({}, { replace: true })
          }}
        />
      ) : null}
      {removing ? <RemoveFirewallDialog f={removing} onClose={() => setRemoving(null)} /> : null}
    </div>
  )
}
