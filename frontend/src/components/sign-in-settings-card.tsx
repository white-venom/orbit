// Settings → "Sign-in" (super admins): offer "Remember me on this computer" on the sign-in page or not. Orbit is also
// opened on shared PCs and RDP servers, where a remembered sign-in would let the next person in. Turning it off also
// ends the sign-ins already remembered (backend deps.session_user).
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Save } from 'lucide-react'
import { isStepUpCancelled } from '@/lib/step-up'
import { REMEMBER_LABEL, rememberSummary, signInApi, type SignInOptions } from '@/lib/sign-in'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input } from '@/components/ui/form'
import { Banner, Skeleton } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'

function SignInForm({ current }: { current: SignInOptions }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [allow, setAllow] = useState(current.allow_remember)
  // A remembered sign-in also ends after this many days without use (backend auth.remember_idle_days).
  const savedIdle = current.remember_idle_days ?? 3
  const [idle, setIdle] = useState(String(savedIdle))
  const idleDays = Number(idle)
  const idleValid = /^\d+$/.test(idle) && idleDays >= 1 && idleDays <= 30
  const changed = allow !== current.allow_remember || (idleValid && idleDays !== savedIdle)
  const save = useMutation({
    mutationFn: () =>
      signInApi.update({
        allow_remember: allow,
        ...(idleValid && idleDays !== savedIdle ? { remember_idle_days: idleDays } : {}),
      }),
    onSuccess: (saved) => {
      qc.setQueryData(['auth-options'], saved)
      toast.success('Sign-in settings saved')
      // Off ends a remembered sign-in in this browser too: ask who is signed in, so the app shows the sign-in page.
      if (!saved.allow_remember) void qc.invalidateQueries({ queryKey: ['me'] })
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
      <Checkbox
        checked={allow}
        onCheckedChange={setAllow}
        label={`Offer "${REMEMBER_LABEL}" on the sign-in page`}
        description={rememberSummary(current)}
      />
      {allow ? (
        <Field
          label="End a remembered sign-in after this many days without use"
          help="1 to 30 days. It ends after the full time above in any case."
          error={idleValid ? null : 'Enter a number from 1 to 30'}
          className="max-w-xs"
        >
          {(p) => (
            <Input {...p} type="number" inputMode="numeric" min={1} max={30} value={idle} onChange={(e) => setIdle(e.target.value)} />
          )}
        </Field>
      ) : null}
      {changed && !allow ? (
        <Banner kind="warn" title="Remembered sign-ins end">
          Everyone who ticked the box is signed out and must sign in again, you too if you ticked it.
        </Banner>
      ) : null}
      <div>
        <Button type="submit" variant="primary" icon={<Save />} loading={save.isPending} disabled={!changed}>
          Save
        </Button>
      </div>
    </form>
  )
}

export function SignInCard() {
  const q = useQuery({ queryKey: ['auth-options'], queryFn: signInApi.options })
  return (
    <Card>
      <CardHeader
        title="Sign-in"
        description="Turn this off if Orbit is opened on shared PCs or RDP servers. Only super admins can change it."
      />
      <CardBody className="flex flex-col gap-4">
        {q.isLoading ? (
          <Skeleton className="h-16 w-full" />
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
          <SignInForm key={JSON.stringify(q.data)} current={q.data} />
        )}
      </CardBody>
    </Card>
  )
}
