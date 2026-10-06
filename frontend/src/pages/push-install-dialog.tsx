// "Install Orbit by IP": an Orbit PC on the same network (the relay) installs Orbit on other Windows PCs by their IP
// or hostname, so nobody has to sit at them. The Windows admin account is typed each time and never stored. Opens
// from the Install agent dialog and from Pending → Unknown devices. Right: devices.install; "Confirm it's you" comes
// up through the shared step-up gate (lib/api.ts).
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Info, MonitorDown, Network, RefreshCw } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { hidePasswords } from '@/lib/hide-passwords'
import { jobPath } from '@/lib/jobs'
import { MAX_TARGETS, parseTargets, pushInstall, pushRelays, relayLabel, targetsError, type PushInput } from '@/lib/push-install'
import { isStepUpCancelled } from '@/lib/step-up'
import { Button, type ButtonProps } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { useToast } from '@/components/ui/toast'

const FORM_ID = 'push-install-form'
const textareaCls =
  'min-h-24 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-[13px] leading-5 text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring disabled:cursor-not-allowed disabled:opacity-60 dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

/** The value, once it has stopped changing for `ms` (the relay list follows the first PC typed). */
function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setSettled(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return settled
}

const pcs = (n: number) => `${n} ${n === 1 ? 'PC' : 'PCs'}`

interface Props {
  open: boolean
  onOpenChange: (v: boolean) => void
  /** IPs or hostnames to start with (one per line in the box). */
  initialTargets?: string[]
  /** Opened on top of another dialog (the Install agent dialog). */
  stacked?: boolean
}

/** Mounted only while open, so the password (and everything else typed) is gone when it closes. */
export function PushInstallDialog(props: Props) {
  return props.open ? <PushInstallForm {...props} /> : null
}

function PushInstallForm({ onOpenChange, initialTargets, stacked }: Props) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [text, setText] = useState(() => (initialTargets ?? []).filter(Boolean).join('\n'))
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  // The relay picked here; null = not picked, so Orbit's suggestion applies.
  const [relayPick, setRelayPick] = useState<string | null>(null)
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const targets = useMemo(() => parseTargets(text), [text])
  const first = useSettled(targets[0] ?? '', 400)
  const relays = useQuery({
    queryKey: ['push-relays', first],
    queryFn: () => pushRelays(first || undefined),
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  })
  const items = useMemo(() => relays.data?.items ?? [], [relays.data])
  const suggestedId = relays.data?.suggested_id ?? null
  const relayId = relayPick ?? (suggestedId != null ? String(suggestedId) : '')
  const relay = items.find((r) => String(r.id) === relayId) ?? null
  const noOnline = !!relays.data && !items.some((r) => r.online)

  const targetsErr = touched ? targetsError(targets) : null
  const userErr = touched && !username.trim() ? 'Give the Windows admin username' : null
  const passErr = touched && !password ? 'Give the password' : null
  const relayErr = !touched
    ? null
    : !relay
      ? 'Pick a relay PC'
      : !relay.online
        ? `${relay.hostname} is offline. Pick an online relay PC.`
        : null

  const push = useMutation({
    mutationFn: (b: PushInput) => pushInstall(b),
    onSuccess: (job, b) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      const via = items.find((r) => r.id === b.relay_id)?.hostname ?? 'the relay PC'
      toast.success(`Installing Orbit on ${pcs(b.targets.length)} via ${via}`)
      navigate(jobPath(job.id))
      onOpenChange(false)
    },
    onError: (e) => {
      if (isStepUpCancelled(e)) return
      setError(e instanceof Error ? e.message : 'Could not start the install')
    },
  })

  function submit() {
    setTouched(true)
    setError(null)
    hidePasswords()
    if (targetsError(targets) || !username.trim() || !password || !relay?.online) return
    push.mutate({ targets, username: username.trim(), password, relay_id: relay.id })
  }

  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      stacked={stacked}
      title="Install Orbit on PCs by IP"
      description="An Orbit PC on their network installs it for you. Nobody has to sit at those PCs."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" form={FORM_ID} variant="primary" icon={<MonitorDown />} loading={push.isPending}>
            Install Orbit
          </Button>
        </>
      }
    >
      <form
        id={FORM_ID}
        noValidate
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field
          label="PCs to install on"
          error={targetsErr}
          help={`One PC per line: IP address or hostname. At most ${MAX_TARGETS}.${targets.length ? ` ${pcs(targets.length)} listed.` : ''}`}
        >
          {(p) => (
            <textarea
              {...p}
              rows={4}
              className={textareaCls}
              value={text}
              spellCheck={false}
              autoComplete="off"
              placeholder={'192.168.5.21\n192.168.5.22'}
              onChange={(e) => setText(e.target.value)}
            />
          )}
        </Field>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Windows admin username" error={userErr} help="e.g. Administrator, or PC-NAME\admin">
            {(p) => (
              <Input {...p} autoComplete="off" spellCheck={false} value={username} onChange={(e) => setUsername(e.target.value)} />
            )}
          </Field>
          <Field label="Password" error={passErr} help="Typed each time. Orbit never stores it.">
            {(p) => <PasswordInput {...p} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />}
          </Field>
        </div>

        <div className="flex flex-col gap-1.5">
          <Field
            label="Relay PC"
            error={relayErr}
            help="The Orbit PC that sends the install to those PCs. One on the same network works best."
          >
            {(p) => (
              <NativeSelect
                {...p}
                value={relayId}
                disabled={relays.isLoading}
                onChange={(e) => {
                  setRelayPick(e.target.value)
                  setError(null)
                }}
              >
                <option value="">
                  {relays.isLoading ? 'Loading…' : items.length ? 'Choose a relay PC…' : 'No Orbit PC can be a relay yet'}
                </option>
                {items.map((r) => (
                  <option key={r.id} value={r.id} disabled={!r.online}>
                    {relayLabel(r)}
                    {r.id === suggestedId ? ' (suggested)' : ''}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          {relays.isError ? (
            <div role="alert" className="flex flex-wrap items-center gap-2 text-xs text-crit">
              <span>
                Could not load the relay PCs: {relays.error instanceof Error ? relays.error.message : 'unknown error'}
              </span>
              <Button size="sm" icon={<RefreshCw />} onClick={() => void relays.refetch()}>
                Retry
              </Button>
            </div>
          ) : noOnline ? (
            <p role="note" className="flex items-start gap-1.5 text-xs text-warn">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              No online Orbit PC can reach those PCs. Turn one on, or check that the relay has the Orbit agent and a
              remote-control link.
            </p>
          ) : null}
        </div>

        <div className="rounded-md border border-border bg-surface-2 px-3 py-2.5 text-xs text-muted">
          <p className="mb-1 flex items-center gap-1.5 font-medium text-text">
            <Info className="size-3.5 shrink-0" aria-hidden />
            Each PC needs
          </p>
          <ul className="flex list-disc flex-col gap-0.5 pl-5">
            <li>To be on.</li>
            <li>File and Printer Sharing and Remote Scheduled Tasks allowed in its firewall.</li>
            <li>
              Your account as a local admin. In a workgroup, use the built-in Administrator account, or set
              LocalAccountTokenFilterPolicy=1 on that PC once.
            </li>
          </ul>
        </div>

        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}

/** "Install on PCs by IP…" button + dialog; only for users who may install Orbit on PCs (devices.install). */
export function PushInstallButton({
  initialTargets,
  label = 'Install on PCs by IP…',
  stacked,
  ...props
}: { initialTargets?: string[]; label?: string; stacked?: boolean } & Pick<ButtonProps, 'variant' | 'size' | 'className'>) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  if (!can('devices.install')) return null
  return (
    <>
      <Button icon={<Network />} onClick={() => setOpen(true)} {...props}>
        {label}
      </Button>
      <PushInstallDialog open={open} onOpenChange={setOpen} initialTargets={initialTargets} stacked={stacked} />
    </>
  )
}

/** The short "install from here" row for the Install agent dialog (Windows tab); nothing without the right. */
export function PushInstallWay({ initialTargets }: { initialTargets?: string[] }) {
  const { can } = useAuth()
  if (!can('devices.install')) return null
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border px-4 py-3">
      <p className="min-w-0 flex-1 basis-56 text-sm text-muted">
        <span className="font-medium text-text">PCs already on the network?</span> Install from here: an Orbit PC on their
        network does it, with a Windows admin account.
      </p>
      <PushInstallButton initialTargets={initialTargets} stacked size="sm" />
    </div>
  )
}
