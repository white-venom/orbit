// Admin → Agent updates → Signing (super admins only, request 138): pair the Orbit Signer on the Orbit PC once, then
// sign and publish a PC Helper release by typing the signing key's passphrase. The passphrase is encrypted in this
// browser for the signer (lib/signing.ts); the steps show live while the signer works.
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, Circle, Copy, KeyRound, Link2, Loader2, PenLine, RotateCcw, Unlink, X } from 'lucide-react'
import { absoluteTime, clockTime, relativeTime } from '@/lib/format'
import { copyText } from '@/lib/install-agent'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  cancelSignJob,
  createSignJob,
  encryptPassphrase,
  jobFailure,
  makePairCode,
  signBlocker,
  SIGNING_QUERY_KEY,
  signingStatus,
  signingView,
  STEP_LABELS,
  unpairSigner,
  visibleSteps,
  type PairCode,
  type SignerInfo,
  type SigningStatus,
  type SignJob,
  type SignStep,
} from '@/lib/signing'
import { RELEASES_QUERY_KEY } from '@/lib/agent-releases'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { Banner, ErrorState, KeyValue, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Field, Input } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

const MAX_PASSPHRASE = 200

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function Seen({ ts }: { ts: string | null }) {
  if (!ts) return <span className="text-subtle">Never</span>
  return (
    <Tooltip content={absoluteTime(ts)}>
      <span tabIndex={0} className="w-fit rounded-sm">
        {relativeTime(ts)}
      </span>
    </Tooltip>
  )
}

function SignerFacts({ signer }: { signer: SignerInfo }) {
  return (
    <KeyValue
      className="max-sm:grid-cols-1 max-sm:gap-y-0.5"
      items={[
        ['Signer', `${signer.host_name || 'Orbit PC'} as ${signer.user_name || 'the operator'}`],
        ['Last seen', <Seen key="seen" ts={signer.last_seen_at} />],
        ['Paired', `${absoluteTime(signer.paired_at)}${signer.paired_by ? ` by ${signer.paired_by}` : ''}`],
        ['Signer key', signer.key_id, true],
      ]}
    />
  )
}

// ---------------------------------------------------------------------------------------------- pairing

function PairPanel({ status, again }: { status: SigningStatus; again: boolean }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [code, setCode] = useState<PairCode | null>(null)
  const [copied, setCopied] = useState(false)
  const pair = useMutation({
    mutationFn: makePairCode,
    onSuccess: (c) => {
      setCode(c)
      setCopied(false)
      void qc.invalidateQueries({ queryKey: SIGNING_QUERY_KEY })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  const copy = async () => {
    if (code) setCopied(await copyText(code.command))
  }
  return (
    <div className="flex flex-col gap-4">
      <ol className="flex list-decimal flex-col gap-1 pl-5 text-sm text-muted">
        <li>Click {again ? '"Pair again"' : '"Pair the signer"'} below. It makes a code that works once, for 10 minutes.</li>
        <li>
          On the Orbit PC, signed in as the operator (the Windows user who owns the signing key), open PowerShell in the Orbit folder
          and run the command shown.
        </li>
        <li>This tab shows the signer as ready within a minute. Then you only type the passphrase to publish.</li>
      </ol>
      {code ? (
        <div className="flex flex-col gap-1.5 rounded-md border border-border bg-surface-2 p-3">
          <label htmlFor="signer-pair-command" className="text-sm font-medium text-text">
            Command for the Orbit PC
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              id="signer-pair-command"
              readOnly
              value={code.command}
              className="min-w-0 flex-[1_1_16rem] font-mono text-[12.5px]"
              onFocus={(e) => e.currentTarget.select()}
              aria-describedby="signer-pair-help"
            />
            <Button icon={copied ? <Check /> : <Copy />} onClick={() => void copy()}>
              {copied ? 'Copied' : 'Copy'}
            </Button>
          </div>
          <p id="signer-pair-help" className="text-xs text-subtle" aria-live="polite">
            Code <span className="font-mono text-text">{code.code}</span> works once, until {clockTime(code.expires_at)}.
            {status.paired ? ' Pairing again replaces the signer that is paired now.' : ''}
          </p>
        </div>
      ) : null}
      <div>
        <Button variant={again ? 'secondary' : 'primary'} icon={<Link2 />} loading={pair.isPending} onClick={() => pair.mutate()}>
          {code ? 'Make a new code' : again ? 'Pair again' : 'Pair the signer'}
        </Button>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- the steps

function StepIcon({ step }: { step: SignStep }) {
  if (step.state === 'done') return <Check className="size-4 text-ok" aria-hidden />
  if (step.state === 'running') return <Loader2 className="size-4 animate-spin text-primary motion-reduce:animate-none" aria-hidden />
  if (step.state === 'failed') return <X className="size-4 text-crit" aria-hidden />
  return <Circle className="size-4 text-subtle" aria-hidden />
}

const stepWord: Record<SignStep['state'], string> = { waiting: 'Waiting', running: 'Running', done: 'Done', failed: 'Failed', skipped: 'Skipped' }

export function StepList({ job }: { job: SignJob }) {
  return (
    <ol className="flex flex-col gap-2" aria-label={`Steps of PC Helper ${job.version}`}>
      {visibleSteps(job).map((s) => (
        <li key={s.step} className="flex items-start gap-2.5">
          <span className="mt-0.5 shrink-0">
            <StepIcon step={s} />
          </span>
          <span className="flex min-w-0 flex-col">
            <span className={s.state === 'waiting' ? 'text-sm text-muted' : 'text-sm text-text'}>
              {STEP_LABELS[s.step]}
              <span className="sr-only">: {stepWord[s.state]}</span>
            </span>
            {s.text ? <span className="break-words text-xs text-subtle">{s.text}</span> : null}
          </span>
        </li>
      ))}
    </ol>
  )
}

function JobPanel({ job, onDismiss, onCancel, cancelling }: { job: SignJob; onDismiss: () => void; onCancel: () => void; cancelling: boolean }) {
  const active = job.state === 'waiting' || job.state === 'running'
  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        PC Helper <span className="font-mono text-text">{job.version}</span> · asked by {job.created_by} <Seen ts={job.created_at} />
      </p>
      {job.state === 'waiting' ? (
        <p className="flex items-center gap-2 text-sm text-muted" role="status">
          <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
          Waiting for the signer on the Orbit PC to pick it up…
        </p>
      ) : null}
      {job.state === 'done' ? (
        <div role="status" className="flex flex-col gap-1 rounded-md border border-border bg-ok-soft px-3 py-2.5 text-sm text-text">
          <p className="flex items-center gap-1.5 font-medium">
            <Check className="size-4 shrink-0 text-ok" aria-hidden />
            PC Helper {job.version} is signed and published.
          </p>
          <p className="text-xs text-muted">
            {job.result?.used_for_new_installs ? 'New installs get it. ' : ''}Roll it out on the Updates tab (test PCs first).
            {job.result ? (
              <>
                {' '}
                Signed with key <span className="font-mono">{job.result.key_id}</span>.
              </>
            ) : null}
          </p>
        </div>
      ) : null}
      {job.state === 'failed' || job.state === 'expired' || job.state === 'cancelled' ? (
        <p role="alert" className="flex items-start gap-1.5 text-sm text-crit">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          {jobFailure(job)}
        </p>
      ) : null}
      <StepList job={job} />
      <div className="flex flex-wrap gap-2">
        {active ? (
          <Button icon={<X />} loading={cancelling} disabled={job.cancel_requested} onClick={onCancel}>
            {job.cancel_requested ? 'Stopping after this step…' : job.state === 'waiting' ? 'Cancel' : 'Stop after this step'}
          </Button>
        ) : job.state === 'done' ? (
          <Button variant="primary" onClick={onDismiss}>
            Done
          </Button>
        ) : (
          <Button variant="primary" icon={<RotateCcw />} onClick={onDismiss}>
            Try again
          </Button>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- sign

function SignForm({ status, notes, setNotes }: { status: SigningStatus; notes: string; setNotes: (v: string) => void }) {
  const qc = useQueryClient()
  const signer = status.signer as SignerInfo
  const [passphrase, setPassphrase] = useState('')
  const [useForNew, setUseForNew] = useState(true)
  const [publishSetup, setPublishSetup] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const blocker = signBlocker(status, passphrase, Date.parse(status.as_of))
  const version = signer.main_version

  const sign = useMutation({
    mutationFn: async () => {
      const enc = await encryptPassphrase(passphrase, signer.key_n, signer.key_e)
      return createSignJob({ version: version ?? '', notes: notes.trim(), use_for_new_installs: useForNew, publish_setup: publishSetup, enc_passphrase: enc, key_id: signer.key_id })
    },
    onSuccess: (job) => {
      setPassphrase('')
      setError(null)
      qc.setQueryData<SigningStatus>(SIGNING_QUERY_KEY, (old) => (old ? { ...old, job } : old))
      void qc.invalidateQueries({ queryKey: SIGNING_QUERY_KEY })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (blocker || sign.isPending) return
    if (passphrase.length > MAX_PASSPHRASE) {
      setError(`The passphrase is longer than ${MAX_PASSPHRASE} characters.`)
      return
    }
    sign.mutate()
  }
  return (
    <form className="flex max-w-3xl flex-col gap-4" onSubmit={submit} noValidate>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-muted">Version on main</span>
        <span className="font-mono text-md font-medium text-text">{version ?? '—'}</span>
        {signer.main_version_released ? <StatusBadge status={{ kind: 'warn', label: 'Already released' }} /> : version ? <StatusBadge status={{ kind: 'info', label: 'Not released yet' }} /> : null}
      </div>
      {signer.main_version_released ? (
        <Banner kind="warn" icon={<AlertTriangle />} title="Nothing new to sign">
          PC Helper {version} is already on the Orbit server, and versions never change. Raise agent\VERSION on main to sign a new one.
        </Banner>
      ) : null}
      <Field label="Notes" help="What changed, shown with the release. Prefilled from the newest commit that touched the PC Helper.">
        {(p) => (
          <textarea
            {...p}
            value={notes}
            maxLength={2000}
            rows={3}
            onChange={(e) => setNotes(e.target.value)}
            className="w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-1.5 text-base text-text placeholder:text-subtle hover:border-muted focus-visible:border-ring dark:bg-surface-2"
          />
        )}
      </Field>
      <Field
        label="Signing key passphrase"
        error={passphrase.length > MAX_PASSPHRASE ? `At most ${MAX_PASSPHRASE} characters` : null}
        help={
          signer.key_has_passphrase === false
            ? 'The signing key has no passphrase: leave this empty. The Orbit server never sees what is typed here.'
            : 'Encrypted in this browser for the Orbit PC. The Orbit server never sees it.'
        }
      >
        {(p) => (
          <PasswordInput
            {...p}
            value={passphrase}
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => setPassphrase(e.target.value)}
            disabled={sign.isPending}
          />
        )}
      </Field>
      <div className="flex flex-col gap-2.5">
        <Checkbox checked={useForNew} onCheckedChange={setUseForNew} label="Use for new installs" description="Install agent, 1-hour links and Orbit Setup give this version." />
        <Checkbox checked={publishSetup} onCheckedChange={setPublishSetup} label="Publish Orbit Setup" description="Put the new Orbit Setup on the Orbit server and on the public download page." />
      </div>
      {error ? (
        <p role="alert" className="flex items-start gap-1.5 text-sm text-crit">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="primary" icon={<PenLine />} loading={sign.isPending} disabled={!!blocker}>
          Sign and publish
        </Button>
        {blocker ? <span className="text-xs text-subtle">{blocker}</span> : <span className="text-xs text-subtle">Asks you to confirm it's you first. Takes a few minutes.</span>}
      </div>
    </form>
  )
}

// ---------------------------------------------------------------------------------------------- the tab

export function SigningTab() {
  const qc = useQueryClient()
  const toast = useToast()
  const [dismissed, setDismissed] = useState<number | null>(null)
  const [pairAgain, setPairAgain] = useState(false)
  const [confirmUnpair, setConfirmUnpair] = useState(false)
  const [notes, setNotes] = useState<string | null>(null)
  const q = useQuery({
    queryKey: SIGNING_QUERY_KEY,
    queryFn: signingStatus,
    refetchInterval: (query) => {
      const job = query.state.data?.job
      return job && (job.state === 'waiting' || job.state === 'running') ? 2_000 : 10_000
    },
  })
  const s = q.data
  // The server's clock (as_of), not the browser's: a finished job shows for 30 minutes.
  const view = signingView(s, dismissed, s ? Date.parse(s.as_of) : 0)

  // Prefilled from the signer's suggestion (the newest commit that touched the PC Helper) until edited.
  const notesValue = notes ?? s?.signer?.suggested_notes ?? ''


  // When a job ends, the release lists change.
  const lastState = useRef<string | null>(null)
  useEffect(() => {
    const key = s?.job ? `${s.job.id}:${s.job.state}` : null
    if (lastState.current && key !== lastState.current && s?.job?.state === 'done') {
      void qc.invalidateQueries({ queryKey: RELEASES_QUERY_KEY })
      void qc.invalidateQueries({ queryKey: ['agent-updates'] })
      void qc.invalidateQueries({ queryKey: ['agent-installer'] })
    }
    lastState.current = key
  }, [s, qc])

  const cancel = useMutation({
    mutationFn: (id: number) => cancelSignJob(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: SIGNING_QUERY_KEY }),
    onError: (e) => toast.error(errorText(e)),
  })
  const unpair = useMutation({
    mutationFn: unpairSigner,
    onSuccess: (st) => {
      qc.setQueryData(SIGNING_QUERY_KEY, st)
      setConfirmUnpair(false)
      setPairAgain(false)
      toast.success('Signer unpaired. It can no longer sign.')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })

  if (q.isError && !s)
    return (
      <Card>
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      </Card>
    )

  const signer = s?.signer ?? null
  const badge =
    view === 'loading'
      ? null
      : !signer
        ? { kind: 'unknown' as const, label: 'Not paired' }
        : signer.online
          ? { kind: 'ok' as const, label: 'Signer ready' }
          : { kind: 'warn' as const, label: 'Signer offline' }

  const dismiss = () => {
    if (s?.job) setDismissed(s.job.id)
  }

  return (
    <div className="flex flex-col gap-5">
      {s?.locked_until && Date.parse(s.locked_until) > Date.parse(s.as_of) ? (
        <Banner kind="crit" icon={<KeyRound />} title="Signing is locked">
          5 wrong passphrases within an hour. It opens again at {clockTime(s.locked_until)}.
        </Banner>
      ) : null}
      {signer?.problem ? (
        <Banner kind="warn" icon={<AlertTriangle />} title="The signer reports a problem">
          {signer.problem}
        </Banner>
      ) : null}
      <Card>
        <CardHeader
          title="Sign and publish PC Helper"
          description="The Orbit Signer on the Orbit PC builds, signs and publishes the release. The signing key never leaves that PC."
          actions={
            <>
              {badge ? <StatusBadge status={badge} /> : null}
              {signer && view !== 'running' ? (
                <>
                  <Button size="sm" icon={<Link2 />} onClick={() => setPairAgain((v) => !v)} aria-expanded={pairAgain}>
                    Pair again
                  </Button>
                  <Button size="sm" variant="danger" icon={<Unlink />} onClick={() => setConfirmUnpair(true)}>
                    Unpair
                  </Button>
                </>
              ) : null}
            </>
          }
        />
        <div className="p-4">
          {view === 'loading' ? (
            <div className="flex flex-col gap-2" aria-busy="true">
              <Skeleton className="h-4 w-1/3" />
              <Skeleton className="h-4 w-2/3" />
              <Skeleton className="h-24 w-full" />
            </div>
          ) : view === 'running' || view === 'done' || view === 'failed' ? (
            <JobPanel job={s!.job as SignJob} onDismiss={dismiss} onCancel={() => s?.job && cancel.mutate(s.job.id)} cancelling={cancel.isPending} />
          ) : view === 'not_paired' ? (
            <div className="flex flex-col gap-3">
              <p className="text-sm text-text">The signer is not paired yet. Pair it once; after that, publishing a release is: type the passphrase, click "Sign and publish".</p>
              <PairPanel status={s!} again={false} />
            </div>
          ) : view === 'offline' ? (
            <div className="flex flex-col gap-4">
              <Banner kind="warn" icon={<AlertTriangle />} title="The signer is offline">
                Last seen {signer?.last_seen_at ? relativeTime(signer.last_seen_at) : 'never'}. Sign in to the Orbit PC as {signer?.user_name || 'the operator'} so the
                signer runs (it starts at logon).
              </Banner>
              <SignerFacts signer={signer as SignerInfo} />
            </div>
          ) : (
            <SignForm status={s!} notes={notesValue} setNotes={setNotes} />
          )}
        </div>
      </Card>
      {signer && pairAgain && view !== 'running' ? (
        <Card>
          <CardHeader title="Pair again" description="For a new Orbit PC or a new operator account. The old signer stops working once the new one is paired." />
          <div className="p-4">
            <PairPanel status={s!} again />
          </div>
        </Card>
      ) : null}
      {signer && view === 'ready' ? (
        <Card>
          <CardHeader title="The signer" />
          <div className="p-4">
            <SignerFacts signer={signer} />
          </div>
        </Card>
      ) : null}
      <ConfirmDialog
        open={confirmUnpair}
        onOpenChange={setConfirmUnpair}
        title="Unpair the signer?"
        body="The signer on the Orbit PC can no longer sign until it is paired again. On that PC, Install-OrbitSigner.ps1 -Uninstall also removes its task and files."
        confirmLabel="Unpair"
        onConfirm={() => unpair.mutate()}
        loading={unpair.isPending}
      />
    </div>
  )
}
