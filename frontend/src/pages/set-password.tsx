import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertCircle, KeyRound } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { Button } from '@/components/ui/button'
import { Field } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'

/**
 * Shown instead of the app while the user still has a temporary password
 * (a new account, or one an admin reset). The API refuses everything else until this is done.
 */
export function SetPasswordPage() {
  const qc = useQueryClient()
  const { user, logout } = useAuth()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const errors = {
    current: touched && !current ? 'Enter the temporary password you signed in with' : null,
    next: touched && next.length < 10 ? 'At least 10 characters' : touched && next === current ? 'Choose a different password' : null,
    confirm: touched && confirm !== next ? 'Passwords do not match' : null,
  }
  const valid = !!current && next.length >= 10 && next !== current && confirm === next

  async function submit(e: FormEvent) {
    e.preventDefault()
    setTouched(true)
    setError(null)
    if (!valid) return
    setBusy(true)
    try {
      await api.changePassword({ current_password: current, new_password: next })
      const me = await api.me()
      qc.setQueryData(['me'], me)
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === 'wrong_password') setError('The temporary password is wrong.')
        else if (err.code === 'same_password') setError('Choose a password different from the temporary one.')
        else if (err.code === 'too_many_attempts') setError('Too many wrong attempts. Try again in 5 minutes.')
        else setError(err.message)
      } else {
        setError('Could not reach the server. Check your network connection.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center bg-bg px-4 py-10">
      <div className="w-full max-w-[400px]">
        <form onSubmit={submit} className="rounded-lg border border-border bg-surface p-6" noValidate>
          <h1 className="text-lg font-semibold">Set a new password</h1>
          <p className="mb-5 mt-0.5 text-sm text-muted">
            {user ? (
              <>
                Signed in as <span className="font-mono text-text">{user.username}</span>.{' '}
              </>
            ) : null}
            Your password was set by an admin. Choose your own before using Orbit.
          </p>
          <div className="flex flex-col gap-4">
            <Field label="Temporary password" error={errors.current}>
              {(p) => (
                <PasswordInput {...p} autoComplete="current-password" autoFocus value={current} onChange={(e) => setCurrent(e.target.value)} />
              )}
            </Field>
            <Field label="New password" error={errors.next} help="At least 10 characters">
              {(p) => <PasswordInput {...p} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />}
            </Field>
            <Field label="Confirm new password" error={errors.confirm}>
              {(p) => <PasswordInput {...p} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
            </Field>
            {error ? (
              <div role="alert" className="flex items-start gap-2 rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
                <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
                {error}
              </div>
            ) : null}
            <Button type="submit" variant="primary" size="lg" loading={busy} icon={<KeyRound />}>
              Save and continue
            </Button>
            <Button variant="ghost" onClick={() => void logout()}>
              Sign out
            </Button>
          </div>
        </form>
      </div>
    </div>
  )
}
