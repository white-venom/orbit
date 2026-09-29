import { useEffect, useState, useSyncExternalStore } from 'react'
import { ShieldCheck } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { stepUpStore } from '@/lib/step-up'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/form'

/**
 * The one "Confirm it's you" dialog. lib/api.ts mounts this host on first use and opens it when the server answers
 * 403 step_up_required; the waiting requests are sent again after a confirmation. Nothing to add on pages.
 */
export function StepUpHost() {
  const requestId = useSyncExternalStore(stepUpStore.subscribe, stepUpStore.snapshot)
  if (requestId === null) return null
  return <StepUpDialog key={requestId} onDone={(ok) => stepUpStore.close(ok)} />
}

function errorText(e: unknown, method: 'password' | 'totp'): string {
  if (e instanceof ApiError) {
    if (e.code === 'wrong_password') return 'Your password is wrong.'
    if (e.code === 'invalid_totp') return 'The 2FA code is wrong or already used. Wait for the next code.'
    if (e.code === 'too_many_attempts') return e.message
    if (e.status === 401) return 'Your session has ended. Sign in again.'
  }
  if (method === 'totp') return 'Could not check the code. Try again.'
  return e instanceof Error ? e.message : 'Could not check your password. Try again.'
}

export function StepUpDialog({ onDone }: { onDone: (ok: boolean) => void }) {
  const [method, setMethod] = useState<'password' | 'totp'>('password')
  const [totpAvailable, setTotpAvailable] = useState(false)
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Super admins with 2-step verification on may use a code instead of the password.
  useEffect(() => {
    let live = true
    api
      .stepUpState()
      .then((s) => live && setTotpAvailable(s.methods.includes('totp')))
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [])

  const value = method === 'password' ? password : code
  const fieldError = touched && !value ? (method === 'password' ? 'Enter your password' : 'Enter the 6-digit code') : null

  async function submit() {
    setTouched(true)
    setError(null)
    if (!value || busy) return
    setBusy(true)
    try {
      await api.stepUp(method === 'password' ? { password } : { totp_code: code })
      onDone(true)
    } catch (e) {
      setBusy(false)
      if (e instanceof ApiError && e.status === 401) {
        onDone(false)
        return
      }
      setError(errorText(e, method))
      if (method === 'password') setPassword('')
      else setCode('')
      setTouched(false)
    }
  }

  function switchTo(next: 'password' | 'totp') {
    setMethod(next)
    setError(null)
    setTouched(false)
  }

  return (
    <Dialog
      open
      stacked
      onOpenChange={(v) => !v && !busy && onDone(false)}
      title="Confirm it's you"
      description="This action needs your password again. It then stays confirmed for 5 minutes."
      footer={
        <>
          <Button onClick={() => onDone(false)} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" icon={<ShieldCheck />} loading={busy} onClick={() => void submit()}>
            Confirm
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
      >
        {/* Keys: switching method mounts a new field, so it gets the focus. */}
        {method === 'password' ? (
          <Field key="password" label="Your password" error={fieldError}>
            {(p) => (
              <Input
                {...p}
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoFocus
              />
            )}
          </Field>
        ) : (
          <Field key="totp" label="6-digit code" help="From your authenticator app" error={fieldError}>
            {(p) => (
              <Input
                {...p}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                className="font-mono tracking-[0.3em]"
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
                autoFocus
              />
            )}
          </Field>
        )}
        {totpAvailable ? (
          <div>
            <Button variant="ghost" size="sm" onClick={() => switchTo(method === 'password' ? 'totp' : 'password')}>
              {method === 'password' ? 'Use a 2FA code instead' : 'Use your password instead'}
            </Button>
          </div>
        ) : null}
        {error ? (
          <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            {error}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}
