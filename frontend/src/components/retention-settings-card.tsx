// Settings → "Data kept" (super admins): how many days each kind of history is kept. Older rows are deleted every
// night (backend app/retention.py), a few thousand at a time. Lowering a value warns first: what is older goes tonight.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Save } from 'lucide-react'
import { absoluteTime, formatNumber, relativeTime } from '@/lib/format'
import { changedDays, daysError, daysInWords, retentionApi, type RetentionSettings } from '@/lib/retention'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/form'
import { Banner, Skeleton } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'

function LastRun({ current }: { current: RetentionSettings }) {
  const run = current.last_run
  if (!run) return <>Not run yet. The first clean-up starts tonight at about {current.run_at} IST.</>
  return (
    <>
      Last clean-up <span title={absoluteTime(run.at)}>{relativeTime(run.at)}</span>: {formatNumber(run.removed)}{' '}
      {run.removed === 1 ? 'row' : 'rows'} deleted
      {run.more ? '; more old rows are left for the next night' : ''}.
    </>
  )
}

function RetentionForm({ current }: { current: RetentionSettings }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(current.kinds.map((k) => [k.key, String(k.days)])),
  )
  const changes = changedDays(current.kinds, values)
  const changed = !!changes && Object.keys(changes).length > 0
  const lowered = current.kinds.filter((k) => changes && changes[k.key] !== undefined && changes[k.key] < k.days)
  const save = useMutation({
    mutationFn: () => retentionApi.update(changes ?? {}),
    onSuccess: (saved) => {
      qc.setQueryData(['retention-settings'], saved)
      toast.success('Data kept settings saved')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not save')
    },
  })

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault()
        if (changed) save.mutate()
      }}
    >
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {current.kinds.map((k) => {
          const text = values[k.key] ?? ''
          const error = daysError(text, k)
          const words = error ? '' : daysInWords(Number(text))
          return (
            <Field
              key={k.key}
              label={`${k.label} (days)`}
              error={error}
              help={`${k.help}. ${words ? `${words[0].toUpperCase()}${words.slice(1)}; ` : ''}default ${k.default_days}.`}
            >
              {(p) => (
                <Input
                  {...p}
                  type="number"
                  inputMode="numeric"
                  min={k.min_days}
                  max={k.max_days}
                  value={text}
                  onChange={(e) => setValues({ ...values, [k.key]: e.target.value })}
                />
              )}
            </Field>
          )
        })}
      </div>
      {lowered.length ? (
        <Banner kind="warn" title="Older rows will be deleted">
          {lowered.map((k) => k.label).join(', ')}: what is older than the new number of days is deleted tonight at about{' '}
          {current.run_at} IST and can't be brought back.
        </Banner>
      ) : null}
      <ul className="flex flex-col gap-1 text-xs text-muted">
        <li>
          Kept by their own rule:{' '}
          {current.fixed.map((f) => `${f.label} ${formatNumber(f.days)} ${f.days === 1 ? 'day' : 'days'}`).join(', ')}.
        </li>
        <li>
          <LastRun current={current} />
        </li>
      </ul>
      <div>
        <Button type="submit" variant="primary" icon={<Save />} loading={save.isPending} disabled={!changed}>
          Save
        </Button>
      </div>
    </form>
  )
}

export function RetentionCard() {
  const q = useQuery({ queryKey: ['retention-settings'], queryFn: retentionApi.get })
  return (
    <Card>
      <CardHeader
        title="Data kept"
        description={`How long Orbit keeps each kind of history. Older rows are deleted every night at about ${q.data?.run_at ?? '01:30'} IST, a few thousand at a time. Only super admins can change this.`}
      />
      <CardBody className="flex flex-col gap-4">
        {q.isLoading ? (
          <Skeleton className="h-40 w-full" />
        ) : q.isError || !q.data ? (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-crit">
              Could not load the settings: {q.error instanceof Error ? q.error.message : 'unknown error'}
            </p>
            <Button size="sm" icon={<RefreshCw />} onClick={() => void q.refetch()}>
              Retry
            </Button>
          </div>
        ) : (
          // Keyed on the saved values, so the form starts again from them after a save.
          <RetentionForm key={JSON.stringify(q.data.kinds)} current={q.data} />
        )}
      </CardBody>
    </Card>
  )
}
