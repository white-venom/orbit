// Phase 3: the "Restrictions" card on the device page: required vs actual per setting, the PC's state, unlocks with a
// countdown (unlock for a time with a reason; end early), exceptions, the drift history and blocked USB drives.
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { History, LockOpen, Plus, RefreshCw, ShieldBan, Trash2, Usb } from 'lucide-react'
import type { DeviceDetail, SecurityFleet } from '@/lib/types'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  countdown,
  deviceStateView,
  hasRestrictionsTab,
  isAlways,
  MODE_LABEL,
  parseSiteText,
  programListText,
  programShortText,
  restrictionsApi,
  settingStateView,
  siteListError,
  unlockChoices,
  useDeviceRestrictions,
  useRestrictionsSummary,
  valueLabel,
  type CatalogSetting,
  type CustomProgram,
  type DeviceRestrictions,
  type DeviceSetting,
  type Mode,
  type Unlock,
} from '@/lib/restrictions'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, Skeleton } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatTile } from '@/components/ui/stat-tile'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { SiteListEditor } from '@/components/site-list-editor'
import { ProgramListEditor } from '@/components/program-list-editor'
import { EnforceSwitch } from '@/components/enforce-switch'

const textareaCls =
  'min-h-20 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

const DAY_MS = 86_400_000

/** A datetime-local input value ("2026-10-05T14:30") for a time, in the browser's time zone. */
function localInput(ms: number): string {
  return new Date(ms - new Date(ms).getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

/** Re-renders every 30 s, so countdowns move. */
function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}

/** The Security page's tile: "Restrictions compliant: N of M" (devices that get a policy). */
/** The unlock dialog's "Always (until I end it)" choice (request 159). */
const ALWAYS_MINUTES = -1

export function RestrictionsTile({ counts, flat }: { counts: SecurityFleet['restrictions'] | undefined; flat?: boolean }) {
  const { can } = useAuth()
  const open = can('restrictions.view') || can('restrictions.assign') || can('restrictions.unlock')
  const link = (state: string) => (open ? `/control/restrictions?tab=compliance&state=${state}` : undefined)
  return (
    <StatTile
      flat={flat}
      label="Restrictions compliant"
      icon={<ShieldBan />}
      loading={!counts}
      value={counts?.compliant}
      of={counts?.devices}
      to={open ? '/control/restrictions?tab=compliance' : undefined}
      emptyHint="No PC has a restriction policy yet"
      parts={
        counts
          ? [
              { kind: 'crit', label: 'drift', value: counts.drift + counts.error, to: link('drift') },
              // Stopped reporting after a drift: only shown when there is one.
              ...(counts.silent ? [{ kind: 'crit' as const, label: 'silent', value: counts.silent, to: link('silent') }] : []),
              { kind: 'warn', label: 'waiting', value: counts.pending, to: link('pending') },
              { kind: 'info', label: 'report only', value: counts.report_only, to: link('report_only') },
              { kind: 'unknown', label: 'need agent 0.3.0', value: counts.not_reported, to: link('not_reported') },
            ]
          : undefined
      }
    />
  )
}

/** The device page's Restrictions tab (shown when hasRestrictionsTab says so). */
export function RestrictionsCard({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const capable = hasRestrictionsTab(d, can)
  const q = useDeviceRestrictions(d.id, capable)
  const summary = useRestrictionsSummary(capable)
  if (!capable) return null
  return (
    <Card>
      {q.isLoading || !q.data ? (
        <>
          <CardHeader title="Restrictions" />
          <CardBody>
            {q.isError ? <p className="text-sm text-crit">Could not load the restrictions of this PC.</p> : <Skeleton className="h-24 w-full" />}
          </CardBody>
        </>
      ) : (
        <RestrictionsBody r={q.data} catalog={summary.data?.catalog} />
      )}
    </Card>
  )
}

function RestrictionsBody({ r, catalog }: { r: DeviceRestrictions; catalog: CatalogSetting[] | undefined }) {
  const qc = useQueryClient()
  const toast = useToast()
  const now = useNow()
  const [unlocking, setUnlocking] = useState<DeviceSetting | null>(null)
  const [ending, setEnding] = useState<Unlock | null>(null)
  const [excepting, setExcepting] = useState(false)
  const [showHistory, setShowHistory] = useState(false)
  const refresh = () => void qc.invalidateQueries({ queryKey: ['restrictions'] })
  const fail = (e: unknown) => {
    if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Something went wrong')
  }

  const apply = useMutation({
    mutationFn: () => restrictionsApi.apply({ device_ids: [r.device_id] }),
    onSuccess: () => toast.success(`Sent to ${r.hostname}: it applies its restrictions now`),
    onError: fail,
  })
  const end = useMutation({
    mutationFn: (u: Unlock) => restrictionsApi.endUnlock(r.device_id, u.id),
    onSuccess: (u) => {
      setEnding(null)
      refresh()
      toast.success(`${u.setting_label} is locked again${u.job_id ? '' : ' at the PC\'s next check (within 15 minutes)'}`)
    },
    onError: fail,
  })
  const dropException = useMutation({
    mutationFn: (setting: string) => restrictionsApi.deleteException(r.device_id, setting),
    onSuccess: () => {
      refresh()
      toast.success('Exception removed: the profile applies again')
    },
    onError: fail,
  })

  const state = deviceStateView[r.state]
  const programsOf = (key: string) => catalog?.find((c) => c.key === key)?.programs ?? null
  const cols: Column<DeviceSetting>[] = [
    {
      key: 'setting',
      header: 'Setting',
      sort: (s) => s.label,
      className: 'min-w-36 whitespace-normal',
      cell: (s) => (
        <span className="flex flex-col">
          <span className="font-medium text-text">{s.label}</span>
          <span className="text-xs text-subtle">
            {s.source === 'exception'
              ? `Exception${s.exception_until ? (isAlways(s.exception_until) ? ', always' : ` until ${absoluteTime(s.exception_until)}`) : ''}${s.exception_by ? ` (set by ${s.exception_by})` : ''}${s.note ? `: ${s.note}` : ''}`
              : s.source_label}
          </span>
        </span>
      ),
    },
    {
      key: 'required',
      header: 'Required',
      sort: (s) => `${s.mode} ${s.value}`,
      className: 'whitespace-normal',
      cell: (s) =>
        s.mode === 'off' ? (
          <span className="text-subtle">Off</span>
        ) : (
          <span className="flex flex-col">
            <span className="text-text">{valueLabel(catalog, s.key, s.value)}</span>
            <span className="text-xs text-subtle">
              {MODE_LABEL[s.mode]}
              {s.held ? ' (the profile enforces it; this PC is not switched to enforce)' : ''}
              {s.key === 'wifi_office_only' && s.ssids.length ? ` · ${s.ssids.join(', ')}` : ''}
            </span>
            {s.key === 'websites' && s.sites?.length ? (
              <span className="text-xs text-subtle" title={s.sites.join('\n')}>
                {s.sites.slice(0, 5).join(', ')}
                {s.sites.length > 5 ? `, and ${s.sites.length - 5} more` : ''}
              </span>
            ) : null}
            {programsOf(s.key)?.length && s.value === 'blocked' ? (
              <span className="text-xs text-subtle" title={programListText(programsOf(s.key) ?? [], s.items, s.custom)}>
                {programShortText(programsOf(s.key) ?? [], s.items, s.custom)}
              </span>
            ) : null}
          </span>
        ),
    },
    {
      key: 'actual',
      header: 'On the PC',
      hideBelow: 'sm',
      cell: (s) => (s.actual ? valueLabel(catalog, s.key, s.actual) : <span className="text-subtle">—</span>),
    },
    {
      key: 'state',
      header: 'State',
      sort: (s) => s.state,
      className: 'whitespace-normal',
      cell: (s) => {
        const v = settingStateView[s.state]
        const label =
          s.state === 'unlocked' && s.unlocked_until
            ? `Unlocked · ${isAlways(s.unlocked_until) ? 'always' : countdown(s.unlocked_until, now)}`
            : v.label
        return (
          <Tooltip content={s.detail ?? v.help}>
            <span className="inline-flex flex-col items-start gap-0.5">
              <StatusBadge status={{ kind: v.kind, label }} />
              {s.detail ? <span className="max-w-56 text-xs text-subtle">{s.detail}</span> : null}
            </span>
          </Tooltip>
        )
      },
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (s) => {
        const active = r.unlocks.find((u) => u.setting === s.key)
        if (active && active.can_end)
          return (
            <Button size="sm" variant="ghost" onClick={() => setEnding(active)}>
              End unlock
            </Button>
          )
        // clipboard_log only says what the copy report keeps: it blocks nothing, so there is nothing to unlock.
        if (r.can_unlock && s.mode === 'enforce' && !active && s.key !== 'clipboard_log')
          return (
            <Button size="sm" icon={<LockOpen />} onClick={() => setUnlocking(s)} aria-label={`Unlock ${s.label}`}>
              Unlock
            </Button>
          )
        return null
      },
    },
  ]

  return (
    <>
      <CardHeader
        title="Restrictions"
        description={
          r.profile ? (
            <>
              Profile <span className="font-medium text-text">{r.profile}</span> · {r.profile_source_label}
            </>
          ) : (
            'No profile'
          )
        }
        actions={
          <>
            <Tooltip content={state.help}>
              <span>
                <StatusBadge status={state} />
              </span>
            </Tooltip>
            {r.can_assign ? (
              <Button size="sm" icon={<RefreshCw />} onClick={() => apply.mutate()} loading={apply.isPending}>
                Apply now
              </Button>
            ) : null}
          </>
        }
      />
      <CardBody className="flex flex-col gap-4">
        {r.silent_detail ? (
          <Banner kind="crit" title="Stopped reporting after a drift">
            {r.silent_detail}
          </Banner>
        ) : null}
        {r.paused ? (
          <Banner kind="warn" title="Emergency pause is on">
            Every restriction is off on every PC until a super admin ends the pause.
          </Banner>
        ) : null}
        {!r.reported ? (
          <Banner kind="unknown" title="Not reported yet">
            This PC has not sent its restriction status. It needs Orbit agent 0.3.0 or later
            {r.agent_version ? ` (it runs ${r.agent_version})` : ''}.
          </Banner>
        ) : null}
        {r.trading && !r.stricter_allowed ? (
          <Banner kind="info" title="Trading PC">
            Stricter changes wait until the market is closed and the change window is open; loosening (an unlock) goes at
            once.
          </Banner>
        ) : null}
        {r.enforce ? <EnforceSwitch r={r} e={r.enforce} catalog={catalog} onDone={refresh} /> : null}
        <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-subtle">
          <span>
            Last checked{' '}
            {r.checked_at ? (
              <span title={absoluteTime(r.checked_at)}>{relativeTime(r.checked_at, now)}</span>
            ) : (
              'never'
            )}
          </span>
          {r.last_fetch_at ? <span title={absoluteTime(r.last_fetch_at)}>Policy fetched {relativeTime(r.last_fetch_at, now)}</span> : null}
          {r.edition ? <span>Windows edition {r.edition}</span> : null}
          {r.reported && !r.policy_current ? <span className="text-warn">A newer policy waits for the PC's next check</span> : null}
        </p>

        <div className="-mx-4 border-y border-border">
          <DataTable
            caption={`Restrictions on ${r.hostname}`}
            rows={r.settings}
            columns={cols}
            rowKey={(s) => s.key}
            pageSize={50}
          />
        </div>

        {r.unlocks.length > 0 ? (
          <section aria-label="Active unlocks" className="flex flex-col gap-2">
            <h3 className="text-sm font-medium text-text">Unlocked now</h3>
            <ul className="flex flex-col divide-y divide-border rounded-md border border-border">
              {r.unlocks.map((u) => (
                <li key={u.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                  <span className="min-w-0">
                    <span className="font-medium text-text">{u.setting_label}</span>{' '}
                    <span className="text-muted">
                      {isAlways(u.until) ? 'Always (until ended)' : `until ${absoluteTime(u.until)} · ${countdown(u.until, now)}`}
                    </span>
                    <span className="block text-xs text-subtle">
                      {u.created_by}: {u.reason}
                    </span>
                  </span>
                  {u.can_end ? (
                    <Button size="sm" onClick={() => setEnding(u)}>
                      End now
                    </Button>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        {r.exceptions.length > 0 || r.can_assign ? (
          <section aria-label="Exceptions" className="flex flex-col gap-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-medium text-text">Exceptions for this PC</h3>
              {r.can_assign ? (
                <Button size="sm" variant="ghost" icon={<Plus />} onClick={() => setExcepting(true)}>
                  Add exception
                </Button>
              ) : null}
            </div>
            {r.exceptions.length === 0 ? (
              <p className="text-sm text-subtle">None: every setting comes from the profile.</p>
            ) : (
              <ul className="flex flex-col divide-y divide-border rounded-md border border-border">
                {r.exceptions.map((e) => (
                  <li key={e.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                    <span className="min-w-0">
                      <span className="font-medium text-text">{e.setting_label}</span>{' '}
                      <span className="text-muted">
                        {MODE_LABEL[e.mode]}: {e.value_label}
                      </span>
                      <span className="block text-xs text-subtle">
                        {e.note} · set by {e.created_by}, {absoluteTime(e.created_at)}
                      </span>
                      <span className={`block text-xs ${e.active ? 'text-subtle' : 'text-warn'}`}>
                        {e.active
                          ? `Ends ${absoluteTime(e.until)}, then the profile applies again`
                          : `Ended ${absoluteTime(e.until)}: the profile applies again`}
                      </span>
                    </span>
                    {e.can_change ? (
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        aria-label={`Remove the ${e.setting_label} exception`}
                        onClick={() => dropException.mutate(e.setting)}
                      >
                        <Trash2 />
                      </Button>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        {r.blocked.length > 0 ? (
          <section aria-label="Blocked on this PC" className="flex flex-col gap-2">
            <h3 className="flex items-center gap-1.5 text-sm font-medium text-text">
              <ShieldBan className="size-4 text-subtle" aria-hidden /> Blocked recently
            </h3>
            <ul className="flex flex-col gap-1 text-sm">
              {r.blocked.slice(0, 5).map((b) => (
                <li key={b.id} className="flex flex-wrap gap-x-2">
                  <span className="text-text">{b.what}</span>
                  <span className="text-muted">
                    {b.would ? 'would be blocked' : 'blocked'} ({b.setting_label}) · {relativeTime(b.at, now)}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        {r.usb_devices.length > 0 ? (
          <p className="flex flex-wrap items-center gap-1.5 text-xs text-subtle">
            <Usb className="size-3.5" aria-hidden /> Plugged in now:{' '}
            {r.usb_devices.map((u) => `${u.name}${u.storage ? ' (storage)' : ''}`).join(', ')}
          </p>
        ) : null}

        {r.history.length > 0 || r.unlock_history.length > 0 ? (
          <div>
            <Button size="sm" variant="ghost" icon={<History />} aria-expanded={showHistory} onClick={() => setShowHistory((v) => !v)}>
              {showHistory ? 'Hide history' : 'Show history'}
            </Button>
            {showHistory ? <HistoryList r={r} catalog={catalog} /> : null}
          </div>
        ) : null}
        <p className="text-xs text-subtle">
          A PC that is retired gets every restriction off at its next check. Profiles, assignments and the whole fleet:{' '}
          <Link to="/control/restrictions" className="text-link underline underline-offset-2">
            Control → Restrictions
          </Link>
        </p>
      </CardBody>

      {unlocking ? <UnlockDialog r={r} setting={unlocking} onClose={() => setUnlocking(null)} onDone={refresh} /> : null}
      {excepting ? <ExceptionDialog r={r} catalog={catalog} onClose={() => setExcepting(false)} onDone={refresh} /> : null}
      <ConfirmDialog
        open={ending !== null}
        onOpenChange={(v) => !v && setEnding(null)}
        title={ending ? `End the ${ending.setting_label} unlock on ${r.hostname}?` : ''}
        body="The setting is locked again: at once when the PC is online, else at its next check."
        confirmLabel="End unlock"
        loading={end.isPending}
        onConfirm={() => ending && end.mutate(ending)}
      />
    </>
  )
}

function HistoryList({ r, catalog }: { r: DeviceRestrictions; catalog: CatalogSetting[] | undefined }) {
  return (
    <div className="mt-2 grid grid-cols-1 gap-4 lg:grid-cols-2">
      <section aria-label="State changes">
        <h3 className="mb-1 text-sm font-medium text-text">State changes</h3>
        {r.history.length === 0 ? (
          <p className="text-sm text-subtle">None yet.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm">
            {r.history.slice(0, 20).map((h, i) => (
              <li key={`${h.at}-${h.setting}-${i}`} className="flex flex-wrap gap-x-2">
                <span className="text-muted" title={absoluteTime(h.at)}>
                  {absoluteTime(h.at)}
                </span>
                <span className="text-text">{h.setting_label}</span>
                <StatusBadge status={settingStateView[h.to_state] ?? { kind: 'unknown', label: h.to_state }} />
                {h.actual && h.to_state !== 'ok' ? (
                  <span className="text-xs text-subtle">found {valueLabel(catalog, h.setting, h.actual)}</span>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </section>
      <section aria-label="Earlier unlocks">
        <h3 className="mb-1 text-sm font-medium text-text">Earlier unlocks</h3>
        {r.unlock_history.length === 0 ? (
          <p className="text-sm text-subtle">None.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm">
            {r.unlock_history.map((u) => (
              <li key={u.id}>
                <span className="text-text">{u.setting_label}</span>{' '}
                <span className="text-muted">
                  {absoluteTime(u.starts_at)} – {absoluteTime(u.ended_at ?? u.until)}
                  {u.ended_at ? ` (ended early by ${u.ended_by})` : ''}
                </span>
                <span className="block text-xs text-subtle">
                  {u.created_by}: {u.reason}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

export function UnlockDialog({
  r,
  setting,
  onClose,
  onDone,
}: {
  r: DeviceRestrictions
  setting: DeviceSetting
  onClose: () => void
  onDone: () => void
}) {
  const toast = useToast()
  const choices = unlockChoices(r.unlock_max_minutes)
  const [minutes, setMinutes] = useState(choices.find((c) => c.minutes === 30)?.minutes ?? choices[0].minutes)
  const [reason, setReason] = useState('')
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reasonError = touched && reason.trim().length < 3 ? 'Say why (at least 3 characters)' : null
  const go = useMutation({
    mutationFn: () =>
      restrictionsApi.unlock(r.device_id, {
        setting: setting.key,
        ...(minutes === ALWAYS_MINUTES ? { always: true } : { minutes }),
        reason: reason.trim(),
      }),
    onSuccess: (u) => {
      onDone()
      onClose()
      toast.success(
        `${u.setting_label} unlocked on ${r.hostname} ${isAlways(u.until) ? 'until you end it' : `until ${absoluteTime(u.until).split(', ')[1]}`}${
          u.job_id ? '' : ' (the PC picks it up at its next check, within 15 minutes)'
        }`,
      )
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not unlock')
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Unlock ${setting.label} on ${r.hostname}`}
      description="Switched off for a time; the PC locks it again by itself when the time is up, even offline."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            icon={<LockOpen />}
            loading={go.isPending}
            onClick={() => {
              setTouched(true)
              if (reason.trim().length >= 3) go.mutate()
            }}
          >
            Unlock
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field
          label="For how long"
          help={minutes === ALWAYS_MINUTES ? 'No end: it stays unlocked until someone ends it.' : `At most ${choices[choices.length - 1].label}, or Always.`}
        >
          {(p) => (
            <NativeSelect {...p} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {choices.map((c) => (
                <option key={c.minutes} value={c.minutes}>
                  {c.label}
                </option>
              ))}
              <option value={ALWAYS_MINUTES}>Always (until I end it)</option>
            </NativeSelect>
          )}
        </Field>
        <Field label="Reason" error={reasonError} help="Kept in the audit log and the compliance report.">
          {(p) => (
            <textarea
              {...p}
              className={textareaCls}
              value={reason}
              maxLength={500}
              placeholder="e.g. Install the DSC token driver"
              onChange={(e) => setReason(e.target.value)}
              onBlur={() => setTouched(true)}
            />
          )}
        </Field>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

export function ExceptionDialog({
  r,
  catalog,
  onClose,
  onDone,
}: {
  r: DeviceRestrictions
  catalog: CatalogSetting[] | undefined
  onClose: () => void
  onDone: () => void
}) {
  const toast = useToast()
  const keys = r.settings.map((s) => s.key)
  const options = (catalog ?? []).filter((c) => keys.includes(c.key))
  const [setting, setSetting] = useState(options[0]?.key ?? 'usb_storage')
  const def = options.find((c) => c.key === setting)
  const current = r.settings.find((s) => s.key === setting)
  const [mode, setMode] = useState<Mode>('enforce')
  const [value, setValue] = useState(current?.value ?? def?.values[0]?.value ?? '')
  const [ssids, setSsids] = useState((current?.ssids ?? []).join(', '))
  const [siteText, setSiteText] = useState((current?.sites ?? []).join('\n'))
  // Remote tools / cloud drives (request 143): starts from the lists in force now.
  const [items, setItems] = useState<string[] | null>(current?.items ?? null)
  const [custom, setCustom] = useState<CustomProgram[]>(current?.custom ?? [])
  const [note, setNote] = useState('')
  const [openedAt] = useState(() => Date.now())
  const [until, setUntil] = useState(() => localInput(openedAt + 7 * DAY_MS))
  const [always, setAlways] = useState(false)
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const untilMs = new Date(until).getTime()
  const untilError =
    !always && (Number.isNaN(untilMs) || untilMs < openedAt + 5 * 60_000 || untilMs > openedAt + 30 * DAY_MS)
      ? 'Pick an end time from 5 minutes to 30 days from now'
      : null
  const noteError = touched && note.trim().length < 3 ? 'Say why this PC is different (at least 3 characters)' : null
  const go = useMutation({
    mutationFn: () =>
      restrictionsApi.setException(r.device_id, {
        setting,
        mode,
        value,
        ssids: setting === 'wifi_office_only' ? ssids.split(',').map((s) => s.trim()).filter(Boolean) : [],
        sites: setting === 'websites' ? parseSiteText(siteText) : [],
        ...(def?.programs?.length ? { items, custom } : {}),
        note: note.trim(),
        ...(always ? { always: true } : { until: new Date(until).toISOString() }),
      }),
    onSuccess: (e) => {
      onDone()
      onClose()
      toast.success(`Exception saved: ${e.setting_label} on ${r.hostname}`)
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not save the exception')
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Exception for ${r.hostname}`}
      description="One setting of this PC that differs from its profile."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            loading={go.isPending}
            onClick={() => {
              setTouched(true)
              const siteBad =
                setting === 'websites' && mode !== 'off' ? siteListError(siteText, mode === 'enforce' && value === 'allow') : null
              setError(siteBad)
              if (note.trim().length >= 3 && !untilError && !siteBad) go.mutate()
            }}
          >
            Save exception
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Setting">
          {(p) => (
            <NativeSelect
              {...p}
              value={setting}
              onChange={(e) => {
                const key = e.target.value
                setSetting(key)
                const cur = r.settings.find((s) => s.key === key)
                setValue(cur?.value ?? options.find((c) => c.key === key)?.values[0]?.value ?? '')
                setSiteText((cur?.sites ?? []).join('\n'))
                setItems(cur?.items ?? null)
                setCustom(cur?.custom ?? [])
              }}
            >
              {options.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Mode">
            {(p) => (
              <NativeSelect {...p} value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
                {(['enforce', 'report', 'off'] as Mode[]).map((m) => (
                  <option key={m} value={m}>
                    {MODE_LABEL[m]}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Value">
            {(p) => (
              <NativeSelect {...p} value={value} onChange={(e) => setValue(e.target.value)} disabled={mode === 'off'}>
                {(def?.values ?? []).map((v) => (
                  <option key={v.value} value={v.value}>
                    {v.label}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        </div>
        {setting === 'wifi_office_only' && value === 'on' ? (
          <Field label="Office Wi-Fi networks (SSIDs)" help="Separate them with commas.">
            {(p) => <Input {...p} value={ssids} onChange={(e) => setSsids(e.target.value)} />}
          </Field>
        ) : null}
        {setting === 'websites' && mode !== 'off' ? (
          <SiteListEditor
            label={value === 'allow' ? 'Sites that may open on this PC' : 'Sites blocked on this PC'}
            text={siteText}
            onChange={setSiteText}
            max={900}
            help="Replaces the group's list for this PC only (it starts from the list in force now)."
          />
        ) : null}
        {def?.programs?.length && mode !== 'off' && value === 'blocked' ? (
          <ProgramListEditor
            label="Programs on this PC"
            programs={def.programs}
            items={items}
            custom={custom}
            maxCustom={def.max_custom ?? undefined}
            onChange={(i, c) => {
              setItems(i)
              setCustom(c)
            }}
          />
        ) : null}
        <Field
          label="Ends on"
          error={untilError}
          help={always ? 'No end: it stays until someone removes it.' : 'At most 30 days, or Always. Then the profile applies again.'}
        >
          {(p) => (
            <Input
              {...p}
              disabled={always}
              type="datetime-local"
              value={until}
              min={localInput(openedAt)}
              max={localInput(openedAt + 30 * DAY_MS)}
              onChange={(e) => setUntil(e.target.value)}
            />
          )}
        </Field>
        <label className="flex items-center gap-2 text-sm text-text">
          <input type="checkbox" checked={always} onChange={(e) => setAlways(e.target.checked)} />
          Always (until I remove it)
        </label>
        <Field label="Note" error={noteError} help="Why this PC is different. Kept with the exception and in the audit log.">
          {(p) => (
            <textarea
              {...p}
              className={textareaCls}
              value={note}
              maxLength={255}
              placeholder="e.g. KYC desk: copies scans to company pendrives"
              onChange={(e) => setNote(e.target.value)}
              onBlur={() => setTouched(true)}
            />
          )}
        </Field>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
