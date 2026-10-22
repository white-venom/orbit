// Pieces of the "Upload release" dialog (request 138, reshaped in 145): the one-time pairing of the Orbit Signer on the
// Orbit PC, the signer's facts, and the live steps of a signing job. The dialog itself is pages/upload-release.tsx.
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Circle, Copy, Link2, Loader2, X } from 'lucide-react'
import { absoluteTime, clockTime, relativeTime } from '@/lib/format'
import { copyText } from '@/lib/install-agent'
import { isStepUpCancelled } from '@/lib/step-up'
import { makePairCode, SIGNING_QUERY_KEY, STEP_LABELS, visibleSteps, type PairCode, type SignerInfo, type SignJob, type SignStep } from '@/lib/signing'
import { Button } from '@/components/ui/button'
import { KeyValue } from '@/components/ui/feedback'
import { Input } from '@/components/ui/form'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

export function Seen({ ts }: { ts: string | null }) {
  if (!ts) return <span className="text-subtle">Never</span>
  return (
    <Tooltip content={absoluteTime(ts)}>
      <span tabIndex={0} className="w-fit rounded-sm">
        {relativeTime(ts)}
      </span>
    </Tooltip>
  )
}

export function SignerFacts({ signer }: { signer: SignerInfo }) {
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

/** The one-time pairing: a code that works once and the exact PowerShell line for the Orbit PC. */
export function PairPanel({ again = false, paired = false }: { again?: boolean; paired?: boolean }) {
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
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted">This is needed only once.</p>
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
            Run it once on the Orbit PC, signed in as the operator (open PowerShell in the Orbit folder). Code{' '}
            <span className="font-mono text-text">{code.code}</span> works once, until {clockTime(code.expires_at)}. This window
            continues by itself when the Orbit PC is ready.
            {paired ? ' Pairing again replaces the signer that is paired now.' : ''}
          </p>
        </div>
      ) : null}
      <div>
        <Button variant={code || again ? 'secondary' : 'primary'} icon={<Link2 />} loading={pair.isPending} onClick={() => pair.mutate()}>
          {code ? 'Make a new code' : 'Pair the Orbit PC'}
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
