import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { BellOff, CheckCheck, CheckCircle2, ListFilter, Search, SlidersHorizontal, X } from 'lucide-react'
import { absoluteTime, relativeTime } from '@/lib/format'
import {
  alertsApi,
  detailEntries,
  groupRules,
  isMuted,
  severityKind,
  severityLabel,
  TABS,
  useAlertRules,
  useAlertSummary,
  useAlerts,
  type AlertItem,
  type AlertRule,
  type AlertSeverity,
  type AlertStatus,
} from '@/lib/alerts'
import { useAuth } from '@/lib/auth'
import { SERVER_ERRORS_PATH } from '@/lib/server-errors'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Input, NativeSelect } from '@/components/ui/form'
import { StatusDot } from '@/components/ui/status'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useToast } from '@/components/ui/toast'
import { ExportButton } from '@/components/export/export-button'

const PAGE_SIZE = 50
/** Request 149: Orbit's own server errors pile up; the alert opens Admin → Server errors (super admins). */
const SERVER_ERRORS_RULE = 'health.server_errors'
const chipTone: Record<string, string> = {
  critical: 'text-crit',
  warning: 'text-warn',
  info: 'text-info',
  resolved: 'text-ok',
}

function Chip({
  label,
  value,
  tone,
  active,
  onClick,
}: {
  label: string
  value: number
  tone: string
  active?: boolean
  onClick?: () => void
}) {
  const body = (
    <>
      <span className={cn('text-md font-semibold tabular-nums', chipTone[tone])}>{value}</span>
      <span className="text-sm text-muted">{label}</span>
    </>
  )
  // No box of its own: it sits in the page card, and only the picked one is marked.
  const cls = cn('inline-flex h-9 items-center gap-2 rounded-md px-3 max-sm:h-11', active && 'bg-surface-3')
  return onClick ? (
    <button type="button" onClick={onClick} aria-pressed={active} className={cn(cls, !active && 'hover:bg-surface-2')}>
      {body}
    </button>
  ) : (
    <span className={cls}>{body}</span>
  )
}

function AlertRow({
  a,
  checked,
  canSelect,
  onCheck,
  onOpen,
}: {
  a: AlertItem
  checked: boolean
  canSelect: boolean
  onCheck: (v: boolean) => void
  onOpen: () => void
}) {
  const muted = isMuted(a)
  return (
    <li className="flex items-center gap-2 px-3 py-2 hover:bg-surface-2 max-sm:min-h-11">
      {canSelect ? (
        <input
          type="checkbox"
          className="size-4 shrink-0"
          checked={checked}
          onChange={(e) => onCheck(e.target.checked)}
          aria-label={`Select: ${a.title}`}
        />
      ) : null}
      <button type="button" onClick={onOpen} className="flex min-h-9 min-w-0 flex-1 items-center gap-2 text-left max-sm:min-h-11">
        <StatusDot status={{ kind: severityKind[a.severity], label: severityLabel[a.severity] }} />
        <span className={cn('min-w-0 flex-1 truncate text-base', muted && 'text-subtle')}>{a.title}</span>
        {a.device_name ? (
          <span className="hidden max-w-[10rem] shrink-0 truncate rounded-sm bg-surface-3 px-1.5 text-xs sm:inline">
            {a.device_name}
            {a.user_name ? <span className="text-subtle"> · {a.user_name}</span> : null}
          </span>
        ) : null}
        {a.count > 1 ? <span className="shrink-0 text-xs text-subtle">×{a.count}</span> : null}
        {muted ? <BellOff className="size-3.5 shrink-0 text-subtle" aria-label="Muted" /> : null}
        <span className="shrink-0 text-xs text-subtle">{relativeTime(a.last_at)}</span>
      </button>
    </li>
  )
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex gap-3 py-1 text-sm">
      <dt className="w-32 shrink-0 text-subtle">{k}</dt>
      <dd className="min-w-0 flex-1 break-words">{v}</dd>
    </div>
  )
}

function AlertDialog({ a, canManage, onClose }: { a: AlertItem; canManage: boolean; onClose: () => void }) {
  const toast = useToast()
  const { isSuperAdmin } = useAuth()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [note, setNote] = useState('')
  const done = (msg: string) => {
    void qc.invalidateQueries({ queryKey: ['alerts'] })
    void qc.invalidateQueries({ queryKey: ['alerts-summary'] })
    toast.success(msg)
    onClose()
  }
  const fail = (e: unknown) => toast.error(e instanceof Error ? e.message : 'Something went wrong')
  const ack = useMutation({ mutationFn: () => alertsApi.ack(a.id, note), onSuccess: () => done('Acknowledged'), onError: fail })
  const resolve = useMutation({ mutationFn: () => alertsApi.resolve(a.id, note), onSuccess: () => done('Resolved'), onError: fail })
  const mute = useMutation({
    mutationFn: (h: number) => alertsApi.mute(a.id, h),
    onSuccess: () => done('Muted'),
    onError: fail,
  })
  const entries = detailEntries(a.detail)
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={a.title}
      description={`${severityLabel[a.severity]} · ${a.rule_label}`}
      footer={
        <div className="flex w-full flex-wrap justify-end gap-2">
          {a.device_id ? (
            <Button
              onClick={() => {
                onClose()
                navigate(`/devices/${a.device_id}`)
              }}
            >
              Open device
            </Button>
          ) : null}
          {a.rule === SERVER_ERRORS_RULE && isSuperAdmin ? (
            <Button
              onClick={() => {
                onClose()
                navigate(SERVER_ERRORS_PATH)
              }}
            >
              Open server errors
            </Button>
          ) : null}
          {canManage && a.status !== 'resolved' ? (
            <>
              <Button onClick={() => mute.mutate(1)} loading={mute.isPending}>
                Mute 1 h
              </Button>
              <Button onClick={() => mute.mutate(24)} loading={mute.isPending}>
                Mute 1 day
              </Button>
              <Button onClick={() => resolve.mutate()} loading={resolve.isPending}>
                Resolve
              </Button>
              {a.status === 'open' ? (
                <Button variant="primary" onClick={() => ack.mutate()} loading={ack.isPending}>
                  Acknowledge
                </Button>
              ) : null}
            </>
          ) : null}
        </div>
      }
    >
      {a.summary ? <p className="mb-3 text-base text-muted">{a.summary}</p> : null}
      <dl className="divide-y divide-border">
        <Row k="First seen" v={absoluteTime(a.first_at)} />
        <Row k="Last seen" v={absoluteTime(a.last_at)} />
        {a.count > 1 ? <Row k="Times" v={String(a.count)} /> : null}
        {a.device_name ? <Row k="Device" v={a.user_name ? `${a.device_name} (${a.user_name})` : a.device_name} /> : null}
        {a.status === 'acked' ? (
          <Row k="Acknowledged" v={`${a.acked_by ?? ''} ${relativeTime(a.acked_at)}${a.ack_note ? `: ${a.ack_note}` : ''}`.trim()} />
        ) : null}
        {a.status === 'resolved' ? (
          <Row k="Resolved" v={`${a.resolved_by ?? ''} ${relativeTime(a.resolved_at)}${a.resolve_reason ? `: ${a.resolve_reason}` : ''}`.trim()} />
        ) : null}
        {isMuted(a) ? <Row k="Muted until" v={absoluteTime(a.muted_until)} /> : null}
        {entries.map(([k, v]) => (
          <Row key={k} k={k} v={v} />
        ))}
      </dl>
      {canManage && a.status !== 'resolved' ? (
        <div className="mt-4">
          <Input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} placeholder="Note (optional)" aria-label="Note" />
        </div>
      ) : null}
    </Dialog>
  )
}

function RulesDialog({ onClose }: { onClose: () => void }) {
  const toast = useToast()
  const qc = useQueryClient()
  const q = useAlertRules(true)
  const [edits, setEdits] = useState<Record<string, { enabled?: boolean; severity?: AlertSeverity }>>({})
  const save = useMutation({
    mutationFn: () => alertsApi.saveRules(edits),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['alert-rules'] })
      toast.success('Rules saved')
      onClose()
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Something went wrong'),
  })
  const val = (r: AlertRule) => ({ enabled: edits[r.id]?.enabled ?? r.enabled, severity: edits[r.id]?.severity ?? r.severity })
  const set = (r: AlertRule, ch: { enabled?: boolean; severity?: AlertSeverity }) =>
    setEdits((e) => ({ ...e, [r.id]: { ...e[r.id], ...ch } }))
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title="Alert rules"
      description="Switch an alert type off, or change how serious it is."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending} disabled={Object.keys(edits).length === 0}>
            Save
          </Button>
        </>
      }
    >
      {q.isLoading ? <Skeleton className="h-24" /> : null}
      {q.error ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {groupRules(q.data ?? []).map(([group, rules]) => (
        <section key={group} className="mb-4 last:mb-0">
          <h3 className="mb-1 text-xs font-medium uppercase tracking-[0.04em] text-subtle">{group}</h3>
          <ul className="divide-y divide-border">
            {rules.map((r) => (
              <li key={r.id} className="flex items-center gap-2 py-1.5">
                <div className="min-w-0 flex-1">
                  <Checkbox checked={val(r).enabled} onCheckedChange={(v) => set(r, { enabled: v })} label={r.label} />
                </div>
                <NativeSelect
                  aria-label={`Severity of ${r.label}`}
                  value={val(r).severity}
                  onChange={(e) => set(r, { severity: e.target.value as AlertSeverity })}
                  className="w-28 shrink-0"
                >
                  <option value="critical">Critical</option>
                  <option value="warning">Warning</option>
                  <option value="info">Info</option>
                </NativeSelect>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </Dialog>
  )
}

export function AlertsPage() {
  const { can, isSuperAdmin } = useAuth()
  const canManage = can('alerts.manage')
  const toast = useToast()
  const qc = useQueryClient()
  const [status, setStatus] = useState<AlertStatus>('open')
  const [severity, setSeverity] = useState<AlertSeverity | undefined>()
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<number[]>([])
  const [openId, setOpenId] = useState<number | null>(null)
  const [rulesOpen, setRulesOpen] = useState(false)
  // A Rules group from the link that opened the page, e.g. the Overview's "Orbit health" card (?group=Orbit+health).
  const [params, setParams] = useSearchParams()
  const group = params.get('group') || undefined

  const summary = useAlertSummary()
  const q = useAlerts({ status, severity, group, q: search.trim() || undefined, limit: PAGE_SIZE, offset: page * PAGE_SIZE })
  const items = q.data?.items ?? []
  const open = items.find((a) => a.id === openId) ?? null
  const s = summary.data

  const bulk = useMutation({
    mutationFn: () => alertsApi.bulk(selected, 'ack'),
    onSuccess: (r) => {
      toast.success(`${r.changed} acknowledged`)
      setSelected([])
      void qc.invalidateQueries({ queryKey: ['alerts'] })
      void qc.invalidateQueries({ queryKey: ['alerts-summary'] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Something went wrong'),
  })

  const reset = () => {
    setPage(0)
    setSelected([])
  }
  const pick = (v: AlertSeverity) => {
    setSeverity((cur) => (cur === v ? undefined : v))
    reset()
  }
  const total = q.data?.total ?? 0
  const selectable = canManage && status === 'open'

  return (
    <div>
      <PageHeader
        title="Alerts"
        description="Things that need a look. Status alerts close by themselves when the problem is gone. Event alerts (USB, crashes) stay until someone resolves them."
        actions={
          <>
            <ExportButton page="alerts" params={{ status, severity, q: search }} />
            {isSuperAdmin ? (
              <Button icon={<SlidersHorizontal />} onClick={() => setRulesOpen(true)}>
                Rules
              </Button>
            ) : null}
          </>
        }
      />
      {/* One card: the counts, the status tabs, the search and the list (hairlines, not a box each). */}
      <Tabs
        value={status}
        onValueChange={(v) => {
          setStatus(v as AlertStatus)
          reset()
        }}
      >
      <Card className="overflow-hidden">
      <div className="flex flex-wrap gap-1 px-2 pt-2 sm:px-3 sm:pt-3">
        <Chip label="Critical" value={s?.critical ?? 0} tone="critical" active={severity === 'critical'} onClick={() => pick('critical')} />
        <Chip label="Warning" value={s?.warning ?? 0} tone="warning" active={severity === 'warning'} onClick={() => pick('warning')} />
        <Chip label="Info" value={s?.info ?? 0} tone="info" active={severity === 'info'} onClick={() => pick('info')} />
        <Chip label="Resolved today" value={s?.resolved_today ?? 0} tone="resolved" />
      </div>
        <TabsList className="mt-2 px-3">
          {TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
      <div className="flex flex-wrap items-center gap-2 p-3">
        <div className="relative min-w-0 flex-1 basis-52">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-subtle max-sm:top-3.5" aria-hidden />
          <Input
            className="pl-8 max-sm:h-11"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value)
              reset()
            }}
            placeholder="Search alerts"
            aria-label="Search alerts"
          />
        </div>
        {severity ? (
          <Button size="sm" icon={<ListFilter />} onClick={() => pick(severity)}>
            {severityLabel[severity]} only
          </Button>
        ) : null}
        {group ? (
          <Button
            size="sm"
            icon={<X />}
            title="Show all alerts again"
            onClick={() => {
              const next = new URLSearchParams(params)
              next.delete('group')
              setParams(next, { replace: true })
              reset()
            }}
          >
            {group} only
          </Button>
        ) : null}
        {selectable && selected.length > 0 ? (
          <Button variant="primary" size="sm" icon={<CheckCheck />} loading={bulk.isPending} onClick={() => bulk.mutate()}>
            Acknowledge {selected.length}
          </Button>
        ) : null}
      </div>
        <TabsContent value={status} className="border-t border-border">
        {q.isLoading ? (
          <div className="space-y-2 p-3">
            <Skeleton className="h-6" />
            <Skeleton className="h-6" />
            <Skeleton className="h-6" />
          </div>
        ) : q.error ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={<CheckCircle2 className="text-ok" />} title={status === 'resolved' ? 'Nothing resolved yet' : 'All clear'}>
            {status === 'open' ? 'No alerts need attention right now.' : undefined}
          </EmptyState>
        ) : (
          <ul className="divide-y divide-border">
            {items.map((a) => (
              <AlertRow
                key={a.id}
                a={a}
                canSelect={selectable}
                checked={selected.includes(a.id)}
                onCheck={(v) => setSelected((cur) => (v ? [...cur, a.id] : cur.filter((x) => x !== a.id)))}
                onOpen={() => setOpenId(a.id)}
              />
            ))}
          </ul>
        )}
        </TabsContent>
      </Card>
      </Tabs>
      {total > PAGE_SIZE ? (
        <div className="mt-3 flex items-center justify-between text-sm text-muted">
          <span>
            {page * PAGE_SIZE + 1}–{Math.min(total, (page + 1) * PAGE_SIZE)} of {total}
          </span>
          <span className="flex gap-2">
            <Button size="sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
              Previous
            </Button>
            <Button size="sm" disabled={(page + 1) * PAGE_SIZE >= total} onClick={() => setPage((p) => p + 1)}>
              Next
            </Button>
          </span>
        </div>
      ) : null}
      {open ? <AlertDialog key={open.id} a={open} canManage={canManage} onClose={() => setOpenId(null)} /> : null}
      {rulesOpen ? <RulesDialog onClose={() => setRulesOpen(false)} /> : null}
    </div>
  )
}
