// "Power": restart, shut down, sleep, wake and "never switch off" for this device. Each action opens a confirm
// dialog naming the device, with the warning minutes, and (when the guard rules refuse it) the reason plus a
// "Force" option for super admins. After it starts, the dialog links to the job.
// Wake-on-LAN (T10): Sleep warns, and needs an extra tick, when Orbit may not be able to wake the PC again; Wake says
// when no other Orbit PC on its network is on to send the wake-up; "Fix wake settings" opens components/wake-card.tsx.
import { useState } from 'react'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Moon, Power, RotateCcw, Sunrise, TimerOff, Wrench } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { useAuth } from '@/lib/auth'
import {
  actionLabel,
  confirmLabel,
  confirmTitle,
  describeAction,
  hasWarning,
  isGuarded,
  jobPath,
  outcomeOf,
  powerApi,
  showsPowerMenu,
  usePowerInfo,
  WAKE_HINT,
  warnChoices,
  warnLabel,
  type PowerAction,
  type PowerInfo,
  type PowerJob,
  type PowerOutcome,
} from '@/lib/power'
import {
  isWakeRefusal,
  needsWakeConfirm,
  noSenderWarning,
  SLEEP_CONFIRM_LABEL,
  sleepWarningTitle,
  wakeStatus,
} from '@/lib/wake'
import { FixWakeDialog } from '@/components/wake-card'
import { Button, ButtonLink } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Banner } from '@/components/ui/feedback'
import { Checkbox, Field, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

const icons: Record<PowerAction, typeof Power> = {
  restart: RotateCcw,
  shutdown: Power,
  sleep: Moon,
  wake: Sunrise,
  cancel: TimerOff,
}

const itemCls =
  'flex h-8 cursor-pointer select-none items-center gap-2 rounded-sm px-2 outline-none data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2'

export function PowerMenu({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const allowed = can('power.control') && showsPowerMenu(d)
  const info = usePowerInfo(d.id, allowed)
  const qc = useQueryClient()
  const toast = useToast()
  const [action, setAction] = useState<PowerAction | null>(null)
  const [fixing, setFixing] = useState(false)

  const protect = useMutation({
    mutationFn: (on: boolean) => powerApi.protect(d.id, on),
    onSuccess: (r) => {
      toast.success(r.power_protect ? `${d.hostname} is marked never switch off` : `${d.hostname} can be switched off again`)
      void qc.invalidateQueries({ queryKey: ['power-info', d.id] })
      void qc.invalidateQueries({ queryKey: ['power-schedules'] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not change “never switch off”'),
  })
  const trading = useMutation({
    mutationFn: (on: boolean) => powerApi.tradingPc(d.id, on),
    onSuccess: (r) => {
      toast.success(
        r.trading_pc
          ? `${d.hostname} is marked a trading PC: no restart or shutdown in market hours`
          : `${d.hostname} is no longer marked a trading PC`,
      )
      void qc.invalidateQueries({ queryKey: ['power-info', d.id] })
      // The switch moves the device between categories: the category shown on its page and in the list changes too.
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['device-categories'] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not change “Trading PC”'),
  })

  if (!allowed) return null
  const protectedNow = info.data?.power_protect ?? false
  const tradingNow = info.data?.trading_pc ?? false
  const wake = info.data?.wake ?? null
  // "Fix wake settings": the user may change devices, and the PC has a setting Orbit can turn on.
  const canFix = !!info.data?.can_fix_wake && !!wake?.fixable && d.os_family !== 'linux'
  // "Trading PC" = the PC's category is protected during market hours. On: it moves into "Trading" (a PC already in a
  // protected category stays there). Off: it has no category.
  const tradingHint = tradingNow
    ? `Category: ${info.data?.category ?? 'Trading'} (protected). Switching off leaves it without a category.`
    : 'Moves this PC into "Trading" (protected in market hours).'

  return (
    <>
      {protectedNow ? (
        <Tooltip content="Restart, shutdown, sleep and power schedules leave this device alone unless a super admin forces it.">
          <span className="inline-flex">
            <StatusBadge status={{ kind: 'info', label: 'Never switch off' }} />
          </span>
        </Tooltip>
      ) : null}
      {tradingNow ? (
        <Tooltip content="Restart, shutdown and sleep are refused while the market is open, unless a super admin forces it.">
          <span className="inline-flex">
            <StatusBadge status={{ kind: 'info', label: 'Trading PC' }} />
          </span>
        </Tooltip>
      ) : null}
      {/* Not modal (like the column chooser): the rest of the page isn't hidden from screen readers while it's open. */}
      <Dropdown.Root modal={false}>
        <Dropdown.Trigger asChild>
          <Button icon={<Power />}>
            Power
            <ChevronDown className="-mr-1 text-subtle" aria-hidden />
          </Button>
        </Dropdown.Trigger>
        <Dropdown.Portal>
          <Dropdown.Content
            align="end"
            sideOffset={6}
            collisionPadding={16}
            className="z-50 min-w-60 rounded-md border border-border bg-surface p-1 text-base shadow-pop"
          >
            {(['restart', 'shutdown', 'sleep', 'wake'] as const).map((a) => {
              const Icon = icons[a]
              return (
                <Dropdown.Item key={a} className={itemCls} onSelect={() => setAction(a)}>
                  <Icon className="size-4 text-subtle" aria-hidden />
                  {actionLabel[a]}
                </Dropdown.Item>
              )
            })}
            {wake ? (
              <p className="flex max-w-60 items-center gap-1.5 px-2 pb-1 text-xs text-subtle">
                Wake from sleep: <StatusBadge status={wakeStatus[wake.state]} />
              </p>
            ) : null}
            {canFix ? (
              <Dropdown.Item className={itemCls} onSelect={() => setFixing(true)}>
                <Wrench className="size-4 text-subtle" aria-hidden />
                Fix wake settings…
              </Dropdown.Item>
            ) : null}
            <Dropdown.Separator className="my-1 h-px bg-border" />
            <Dropdown.Item className={itemCls} onSelect={() => setAction('cancel')}>
              <TimerOff className="size-4 text-subtle" aria-hidden />
              {actionLabel.cancel}
            </Dropdown.Item>
            <Dropdown.Separator className="my-1 h-px bg-border" />
            <Dropdown.CheckboxItem
              className={itemCls}
              checked={protectedNow}
              disabled={!info.data || protect.isPending}
              onCheckedChange={(on) => protect.mutate(on === true)}
            >
              <span className="flex size-4 items-center justify-center" aria-hidden>
                <Dropdown.ItemIndicator>
                  <Check className="size-4 text-primary" />
                </Dropdown.ItemIndicator>
              </span>
              Never switch off
            </Dropdown.CheckboxItem>
            <Dropdown.CheckboxItem
              className={itemCls}
              checked={tradingNow}
              disabled={!info.data || trading.isPending}
              onCheckedChange={(on) => trading.mutate(on === true)}
            >
              <span className="flex size-4 items-center justify-center" aria-hidden>
                <Dropdown.ItemIndicator>
                  <Check className="size-4 text-primary" />
                </Dropdown.ItemIndicator>
              </span>
              Trading PC (not in market hours)
            </Dropdown.CheckboxItem>
            <p className="max-w-60 px-2 pb-1 text-xs text-subtle">{tradingHint}</p>
          </Dropdown.Content>
        </Dropdown.Portal>
      </Dropdown.Root>
      {action ? (
        <PowerDialog
          key={action}
          d={d}
          action={action}
          info={info.data}
          infoLoading={info.isLoading}
          onClose={() => setAction(null)}
          onFixWake={
            canFix
              ? () => {
                  setAction(null)
                  setFixing(true)
                }
              : undefined
          }
        />
      ) : null}
      {fixing ? <FixWakeDialog d={d} onClose={() => setFixing(false)} /> : null}
    </>
  )
}

function PowerDialog({
  d,
  action,
  info,
  infoLoading,
  onClose,
  onFixWake,
}: {
  d: DeviceDetail
  action: PowerAction
  info: PowerInfo | undefined
  infoLoading: boolean
  onClose: () => void
  /** Opens "Fix wake settings" instead (when the user may and the PC has a setting Orbit can turn on). */
  onFixWake?: () => void
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const defaultWarn = info?.warn_minutes ?? 5
  const [warn, setWarn] = useState(defaultWarn)
  const [force, setForce] = useState(false)
  const [confirmNoWake, setConfirmNoWake] = useState(false)
  const [done, setDone] = useState<{ job: PowerJob; outcome: PowerOutcome } | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = useMutation({
    mutationFn: () =>
      powerApi.run(d.id, {
        action,
        ...(hasWarning(action) ? { warn_minutes: warn } : {}),
        ...(force ? { force: true } : {}),
        ...(action === 'sleep' && confirmNoWake ? { confirm_no_wake: true } : {}),
      }),
    onSuccess: (job) => {
      const outcome = outcomeOf(job, action, d.hostname)
      setDone({ job, outcome })
      setError(null)
      if (outcome.kind === 'started') toast.success(outcome.message)
      void qc.invalidateQueries({ queryKey: ['power-info', d.id] })
      void qc.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not start it'),
  })

  // A refusal the server just gave wins over the earlier check (things change: someone logged in meanwhile).
  const refusedNow = done?.outcome.kind === 'refused' ? done.outcome.reason : null
  // Sleep refused because Orbit may not wake the PC again: that is the wake warning below (a tick, not a force).
  const wakeRefusedNow = isWakeRefusal(refusedNow)
  const refusal = (wakeRefusedNow ? null : refusedNow) ?? (isGuarded(action) ? (info?.refusals[action] ?? null) : null)
  const skip = done ? null : (info?.skips[action] ?? null)
  const canForce = info?.can_force ?? false
  const started = done !== null && done.outcome.kind !== 'refused'
  // Without a remote-control link Orbit can't reach the PC (wake goes through another PC on its network).
  const noLink = info !== undefined && !info.linked && action !== 'wake'
  const wake = info?.wake ?? null
  const sleepWarning = action === 'sleep' && (needsWakeConfirm(wake) || wakeRefusedNow) ? wake : null
  const needsTick = action === 'sleep' && (needsWakeConfirm(wake) || wakeRefusedNow) && !confirmNoWake
  const senderWarning = action === 'wake' ? noSenderWarning(wake) : null
  const blocked = noLink || skip !== null || (refusal !== null && !(canForce && force)) || needsTick

  const footer = started ? (
    <>
      <ButtonLink to={jobPath(done.job.id)} variant="secondary">
        Open the job
      </ButtonLink>
      <Button variant="primary" onClick={onClose}>
        Close
      </Button>
    </>
  ) : (
    <>
      <Button onClick={onClose}>Cancel</Button>
      <Button
        variant={action === 'wake' || action === 'cancel' ? 'primary' : 'danger-solid'}
        onClick={() => run.mutate()}
        loading={run.isPending}
        disabled={blocked || infoLoading}
      >
        {refusal && force ? `Force: ${confirmLabel(action, warn).toLowerCase()}` : confirmLabel(action, warn)}
      </Button>
    </>
  )

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} title={confirmTitle(action, d.hostname)} footer={footer}>
      <div className="flex flex-col gap-4">
        {started ? (
          <Banner
            kind={done.outcome.kind === 'started' ? 'ok' : 'unknown'}
            title={done.outcome.kind === 'started' ? done.outcome.message : 'Nothing to do'}
          >
            {done.outcome.kind === 'skipped'
              ? `${done.outcome.reason}. The job shows it as skipped.`
              : 'Follow its progress on the job page. A PC that is off is not switched later: the job ends after 30 minutes.'}
          </Banner>
        ) : (
          <>
            <p className="text-base text-muted">{describeAction(action, hasWarning(action) ? warn : 0)}</p>
            {noLink ? (
              <Banner kind="warn" title="No remote-control link yet">
                {info?.link_reason ?? 'This PC’s Orbit agent hasn’t reported its MeshCentral id'}. Orbit can’t reach it
                until then; wake-up still works.
              </Banner>
            ) : null}
            {hasWarning(action) ? (
              <Field label="Warning before" help="The logged-in users see a countdown with this time.">
                {(p) => (
                  <NativeSelect {...p} value={warn} onChange={(e) => setWarn(Number(e.target.value))}>
                    {warnChoices(defaultWarn).map((m) => (
                      <option key={m} value={m}>
                        {warnLabel(m)}
                        {m === defaultWarn ? ' (default)' : ''}
                      </option>
                    ))}
                  </NativeSelect>
                )}
              </Field>
            ) : null}
            {action === 'wake' ? <p className="text-sm text-subtle">{WAKE_HINT}</p> : null}
            {action === 'wake' && wake && wake.state !== 'yes' ? (
              <p className="text-sm text-muted">
                <StatusBadge status={wakeStatus[wake.state]} /> {wake.reason}.
              </p>
            ) : null}
            {senderWarning && !skip ? (
              <Banner kind="warn" title="Nothing on its network can send the wake-up now">
                {senderWarning}
              </Banner>
            ) : null}
            {sleepWarning || (action === 'sleep' && wakeRefusedNow) ? (
              <>
                <Banner
                  kind={sleepWarning?.state === 'no' ? 'crit' : 'warn'}
                  title={sleepWarning ? sleepWarningTitle(sleepWarning) : 'Orbit may not be able to wake this PC again'}
                  action={
                    onFixWake && sleepWarning?.fixable ? (
                      <Button size="sm" icon={<Wrench />} onClick={onFixWake}>
                        Fix wake settings
                      </Button>
                    ) : undefined
                  }
                >
                  {sleepWarning ? `${sleepWarning.reason}.` : refusedNow}{' '}
                  Someone at the PC must press its power button to wake it.
                  {sleepWarning?.fix ? ` ${sleepWarning.fix}.` : ''}
                </Banner>
                <Checkbox checked={confirmNoWake} onCheckedChange={setConfirmNoWake} label={SLEEP_CONFIRM_LABEL} />
              </>
            ) : null}
            {skip ? (
              <Banner kind="unknown" title="Nothing to do now">
                {skip}.
              </Banner>
            ) : null}
            {refusal ? (
              <Banner kind="crit" title="Orbit refuses this">
                {refusal}.{' '}
                {canForce
                  ? 'As a super admin you can force it; the audit log records it as forced.'
                  : 'Only a super admin can force it.'}
              </Banner>
            ) : null}
            {refusal && canForce ? (
              <Checkbox
                checked={force}
                onCheckedChange={setForce}
                label="Force it anyway"
                description="Ignores the rule above for this one action."
              />
            ) : null}
            {error ? (
              <p role="alert" className="text-sm text-crit">
                {error}
              </p>
            ) : null}
          </>
        )}
      </div>
    </Dialog>
  )
}
