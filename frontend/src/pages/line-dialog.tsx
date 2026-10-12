// Add, edit and remove a line: a trading line (leased circuit to a trading member's / exchange network,
// checked by pinging its gateway IPs from a PC on the trading network) or an internet line (leased line or
// broadband). Monitoring settings only: nothing is changed on the line, the router or the firewall.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import {
  CHECK_METHOD_LABEL,
  DAY_SHORT,
  defaultMarketHours,
  initialLineForm,
  LINE_KIND_LABEL,
  lineBody,
  MEMBER_SUGGESTIONS,
  PAIR_ROLE_LABEL,
  SEGMENTS,
  validateLineForm,
  withSegments,
  type LineForm,
} from '@/lib/lines'
import type { Branch, CheckMethod, DeviceSummary, Firewall, Line, LineKind, PairRole } from '@/lib/types'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

/** Devices that run the Orbit agent and so can ping the trading gateways. */
const CHECKER_TYPES = ['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client']

function checkerOptions(items: DeviceSummary[] | undefined, current: Line | null): { id: number; label: string }[] {
  const out = (items ?? [])
    .filter((d) => CHECKER_TYPES.includes(d.type) && d.discovered_by === 'agent')
    .map((d) => ({ id: d.id, label: `${d.hostname}${d.primary_ip ? ` (${d.primary_ip})` : ''}` }))
    .sort((a, b) => a.label.localeCompare(b.label))
  if (current?.check_device_id && !out.some((o) => o.id === current.check_device_id))
    out.unshift({ id: current.check_device_id, label: current.check_device_name ?? `Device ${current.check_device_id}` })
  return out
}

const TEXTAREA =
  'w-full rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-sm text-text placeholder:text-subtle hover:border-muted focus-visible:border-ring aria-[invalid=true]:border-crit-dot dark:bg-surface-2'

function useInvalidateLines() {
  const qc = useQueryClient()
  return () => {
    for (const key of ['lines', 'firewalls', 'overview']) void qc.invalidateQueries({ queryKey: [key] })
  }
}

export function LineDialog({
  line,
  kind = 'internet',
  branches,
  firewalls,
  onClose,
  onSaved,
  initial,
}: {
  line: Line | null
  /** Kind of a new line (the section's "Add" button); ignored when editing. */
  kind?: LineKind
  branches: Branch[]
  /** Firewalls the user can see; empty hides the firewall fields. */
  firewalls: Firewall[]
  onClose: () => void
  onSaved?: (l: Line) => void
  /** Prefilled values for a new line, e.g. from Networks → "Add it as an internet line". */
  initial?: Partial<Pick<LineForm, 'name' | 'staticIps'>>
}) {
  const { user } = useAuth()
  const toast = useToast()
  const invalidate = useInvalidateLines()
  const allowNoBranch = user?.role === 'super_admin' || !!user?.scope.all
  const [form, setForm] = useState<LineForm>(() => ({ ...initialLineForm(line, kind), ...(line ? {} : initial) }))
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const set = (patch: Partial<LineForm>) => setForm((f) => ({ ...f, ...patch }))
  const errors = touched ? validateLineForm(form, { branchRequired: !allowNoBranch }) : {}
  const isExchange = form.kind === 'exchange'
  const devices = useQuery({
    queryKey: ['devices', 'line-checkers'],
    queryFn: () => api.devices({ limit: 500 }),
    enabled: isExchange && form.checkMethod === 'agent',
  })
  const checkers = checkerOptions(devices.data?.items, line)
  const defaults = defaultMarketHours(form.segments)

  const m = useMutation({
    mutationFn: () => (line ? api.updateLine(line.id, lineBody(form)) : api.createLine(lineBody(form))),
    onSuccess: (l) => {
      toast.success(line ? `${l.name} saved` : `${l.name} added. Its status shows once the checks run (1–2 minutes).`)
      invalidate()
      onSaved?.(l)
      onClose()
    },
    onError: (e) => setServerError(e instanceof Error ? e.message : 'Could not save the line'),
  })

  function submit() {
    setTouched(true)
    setServerError(null)
    if (Object.keys(validateLineForm(form, { branchRequired: !allowNoBranch })).length > 0) return
    m.mutate()
  }

  const title = line ? `Edit ${line.name}` : isExchange ? 'Add trading line' : 'Add internet line'
  const description = isExchange
    ? "A leased circuit to a trading member's or an exchange's network. A PC on the trading network pings its gateway IPs every 30 seconds; nothing is changed on the line or the firewall."
    : 'A leased line or broadband connection. Orbit only watches it; nothing is changed on the line or the firewall.'

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={title}
      description={description}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={m.isPending} onClick={submit}>
            {line ? 'Save changes' : 'Add line'}
          </Button>
        </>
      }
    >
      <form
        className="grid grid-cols-1 gap-3 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field
          label="Name"
          error={errors.name}
          help={isExchange ? 'What the office calls it, e.g. Share India Airtel' : 'What the office calls it, e.g. Airtel lease line 1'}
        >
          {(p) => <Input {...p} value={form.name} maxLength={120} onChange={(e) => set({ name: e.target.value })} autoFocus={!line} />}
        </Field>
        <Field label="Type">
          {(p) => (
            <NativeSelect {...p} value={form.kind} onChange={(e) => set({ kind: e.target.value as LineKind })}>
              {(Object.keys(LINE_KIND_LABEL) as LineKind[]).map((k) => (
                <option key={k} value={k}>
                  {LINE_KIND_LABEL[k]}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        {isExchange ? (
          <>
            <Field label="Member" help="The trading member or broker network the line goes to, e.g. Share India. Lines of one member form a pair.">
              {(p) => (
                <>
                  <Input {...p} list="line-member-suggestions" value={form.member} maxLength={80} onChange={(e) => set({ member: e.target.value })} />
                  <datalist id="line-member-suggestions">
                    {MEMBER_SUGGESTIONS.map((s) => (
                      <option key={s} value={s} />
                    ))}
                  </datalist>
                </>
              )}
            </Field>
            <Field label="Provider" help="The telco that runs the circuit, e.g. Tata or Airtel.">
              {(p) => <Input {...p} value={form.isp} maxLength={120} onChange={(e) => set({ isp: e.target.value })} placeholder="Tata" />}
            </Field>
            <fieldset className="flex flex-col gap-1.5 sm:col-span-2">
              <legend className="mb-1.5 text-sm font-medium text-text">Segments carried</legend>
              <div className="flex flex-wrap gap-x-4 gap-y-1.5" role="group" aria-label="Segments carried">
                {SEGMENTS.map((s) => (
                  <label key={s} className="inline-flex min-h-8 items-center gap-1.5 text-sm text-text">
                    <input
                      type="checkbox"
                      className="size-4 accent-primary"
                      checked={form.segments.includes(s)}
                      onChange={(e) =>
                        setForm((f) => withSegments(f, e.target.checked ? [...f.segments, s] : f.segments.filter((x) => x !== s)))
                      }
                    />
                    {s}
                  </label>
                ))}
              </div>
              {errors.segments ? (
                <p className="text-xs text-crit" role="alert">
                  {errors.segments}
                </p>
              ) : (
                <p className="text-xs text-subtle">The exchanges traded over this line. Their sessions set the market hours below.</p>
              )}
            </fieldset>
            <Field
              label="Gateway IPs to ping"
              error={errors.probeIps}
              className="sm:col-span-2"
              help="The trading gateway / router IPs of this line, one per line (IPv4, up to 8). The line is down when none answers."
            >
              {(p) => (
                <textarea
                  {...p}
                  rows={3}
                  spellCheck={false}
                  value={form.probeIps}
                  onChange={(e) => set({ probeIps: e.target.value })}
                  placeholder="192.168.22.1"
                  className={TEXTAREA}
                />
              )}
            </Field>
            <Field
              label="Checked from"
              help="The Orbit server can't reach trading gateways that are only routed on the trading network: pick a PC there."
            >
              {(p) => (
                <NativeSelect {...p} value={form.checkMethod} onChange={(e) => set({ checkMethod: e.target.value as CheckMethod })}>
                  {(Object.keys(CHECK_METHOD_LABEL) as CheckMethod[]).map((k) => (
                    <option key={k} value={k}>
                      {CHECK_METHOD_LABEL[k]}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
            {form.checkMethod === 'agent' ? (
              <Field
                label="Checker PC"
                error={errors.checkDeviceId}
                help="A PC or server with the Orbit agent on the trading network. It gets the IPs automatically."
              >
                {(p) => (
                  <NativeSelect {...p} value={form.checkDeviceId} onChange={(e) => set({ checkDeviceId: e.target.value })}>
                    <option value="">{devices.isLoading ? 'Loading devices…' : 'Choose a PC…'}</option>
                    {checkers.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.label}
                      </option>
                    ))}
                  </NativeSelect>
                )}
              </Field>
            ) : (
              <p className="self-end pb-1 text-xs text-subtle">
                Zabbix on the Orbit server pings the IPs. Use it only when the server can reach them.
              </p>
            )}
            <Field label="Role in the pair" help="Optional. Which line normally carries the trading traffic.">
              {(p) => (
                <NativeSelect {...p} value={form.pairRole} onChange={(e) => set({ pairRole: e.target.value as '' | PairRole })}>
                  <option value="">Not set</option>
                  {(Object.keys(PAIR_ROLE_LABEL) as PairRole[]).map((r) => (
                    <option key={r} value={r}>
                      {PAIR_ROLE_LABEL[r]}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
            <Field
              label="Latency limit (ms)"
              error={errors.latencyThreshold}
              help="Above this average ping time the line shows as degraded. Default 50."
            >
              {(p) => (
                <Input {...p} inputMode="numeric" value={form.latencyThreshold} onChange={(e) => set({ latencyThreshold: e.target.value })} />
              )}
            </Field>
            <fieldset className="flex flex-col gap-1.5 sm:col-span-2">
              <legend className="mb-1.5 text-sm font-medium text-text">Market hours (IST)</legend>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Market opens">
                  {(p) => (
                    <Input
                      {...p}
                      type="time"
                      step={60}
                      value={form.marketStart}
                      aria-invalid={errors.marketHours ? true : undefined}
                      onChange={(e) => set({ marketStart: e.target.value })}
                    />
                  )}
                </Field>
                <Field label="Market closes">
                  {(p) => (
                    <Input
                      {...p}
                      type="time"
                      step={60}
                      value={form.marketEnd}
                      aria-invalid={errors.marketHours ? true : undefined}
                      onChange={(e) => set({ marketEnd: e.target.value })}
                    />
                  )}
                </Field>
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-1.5 pt-1" role="group" aria-label="Trading days">
                {DAY_SHORT.map((d, i) => (
                  <label key={d} className="inline-flex min-h-8 items-center gap-1.5 text-sm text-text">
                    <input
                      type="checkbox"
                      className="size-4 accent-primary"
                      checked={form.marketDays.includes(i)}
                      onChange={(e) =>
                        set({ marketDays: e.target.checked ? [...form.marketDays, i] : form.marketDays.filter((x) => x !== i) })
                      }
                    />
                    {d}
                  </label>
                ))}
              </div>
              {errors.marketHours ? (
                <p className="text-xs text-crit" role="alert">
                  {errors.marketHours}
                </p>
              ) : (
                <p className="text-xs text-subtle">
                  {form.segments.length ? form.segments.join(' + ') : 'These segments'} usually trade {defaults.start}–{defaults.end} Monday
                  to Friday. Failures inside these hours are critical; outside them they are only noted. Uptime counts only these hours.
                </p>
              )}
            </fieldset>
          </>
        ) : (
          <Field label="Internet provider (ISP)">
            {(p) => <Input {...p} value={form.isp} maxLength={120} onChange={(e) => set({ isp: e.target.value })} placeholder="Airtel" />}
          </Field>
        )}
        <Field label="Speed (Mbps)" error={errors.speed} help="Optional. Used for the usage bars.">
          {(p) => <Input {...p} inputMode="numeric" value={form.speed} onChange={(e) => set({ speed: e.target.value })} placeholder="100" />}
        </Field>
        <Field label="Branch" error={errors.branchId}>
          {(p) => (
            <NativeSelect {...p} value={form.branchId} onChange={(e) => set({ branchId: e.target.value })}>
              <option value="" disabled={!allowNoBranch}>
                {allowNoBranch ? 'No branch' : 'Choose a branch…'}
              </option>
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Circuit ID" help="Optional. The provider's ID, for complaints.">
          {(p) => <Input {...p} className="font-mono" value={form.circuitId} maxLength={120} onChange={(e) => set({ circuitId: e.target.value })} />}
        </Field>
        <Field label={isExchange ? 'Provider support phone' : 'ISP support phone'} help="Optional. Shown as a call link.">
          {(p) => <Input {...p} type="tel" value={form.supportPhone} maxLength={40} onChange={(e) => set({ supportPhone: e.target.value })} />}
        </Field>
        {isExchange ? (
          <Field
            label="Pair group"
            help="Optional. Lines with the same group show as one redundant pair. Empty = grouped by member."
          >
            {(p) => (
              <Input
                {...p}
                value={form.pairGroup}
                maxLength={40}
                onChange={(e) => set({ pairGroup: e.target.value })}
                placeholder={form.member || 'Same as member'}
              />
            )}
          </Field>
        ) : (
          <>
            <Field label="Gateway IP" error={errors.gateway} help="Optional. The ISP router's address on this line.">
              {(p) => <Input {...p} className="font-mono" value={form.gateway} onChange={(e) => set({ gateway: e.target.value })} placeholder="203.0.113.1" />}
            </Field>
            <Field
              label="Static IPs"
              error={errors.staticIps}
              className="sm:col-span-2"
              help="Optional. One per line or separated by commas. The outside check tests these addresses."
            >
              {(p) => (
                <textarea {...p} rows={3} spellCheck={false} value={form.staticIps} onChange={(e) => set({ staticIps: e.target.value })} className={TEXTAREA} />
              )}
            </Field>
          </>
        )}
        {firewalls.length > 0 ? (
          <>
            <Field label="Firewall" help="Optional. The firewall this line is plugged into.">
              {(p) => (
                <NativeSelect {...p} value={form.firewallId} onChange={(e) => set({ firewallId: e.target.value })}>
                  <option value="">No firewall</option>
                  {firewalls.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.name}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
            <Field label="Firewall port" help="The WAN interface name, e.g. wan1. The line takes its traffic from it.">
              {(p) => (
                <Input
                  {...p}
                  className="font-mono"
                  value={form.firewallPort}
                  maxLength={40}
                  disabled={!form.firewallId}
                  onChange={(e) => set({ firewallPort: e.target.value })}
                  placeholder="wan1"
                />
              )}
            </Field>
          </>
        ) : null}
        {serverError ? (
          <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit sm:col-span-2">
            {serverError}
          </p>
        ) : null}
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

export function RemoveLineDialog({ line, onClose }: { line: Line; onClose: () => void }) {
  const toast = useToast()
  const invalidate = useInvalidateLines()
  const m = useMutation({
    mutationFn: () => api.deleteLine(line.id),
    onSuccess: () => {
      toast.success(`${line.name} removed`)
      invalidate()
      onClose()
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not remove the line'),
  })
  const extra = line.kind === 'exchange' ? ' Its ping checks are removed too.' : ''
  return (
    <ConfirmDialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Remove ${line.name}?`}
      confirmLabel="Remove line"
      loading={m.isPending}
      onConfirm={() => m.mutate()}
      body={`Orbit stops watching ${line.name}${line.isp ? ` (${line.isp})` : ''} and forgets its settings.${extra} Nothing is changed on the line or the firewall.`}
    />
  )
}
