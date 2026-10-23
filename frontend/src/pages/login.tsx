import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, LockKeyhole } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { loginBody, REMEMBER_LABEL, rememberHint, signInApi } from '@/lib/sign-in'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { SetupThisPc } from '@/components/setup-this-pc'
import { openedByIp } from '@/lib/setup-this-pc'

export function LoginPage() {
  const qc = useQueryClient()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [remember, setRemember] = useState(false)
  const [totp, setTotp] = useState('')
  const [needTotp, setNeedTotp] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Whether "Remember me" is offered (a super admin can turn it off). The box stays hidden until the answer comes.
  const options = useQuery({ queryKey: ['auth-options'], queryFn: signInApi.options, staleTime: 60_000, retry: false })
  const allowRemember = options.data?.allow_remember === true

  async function submit(e: FormEvent) {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const res = await api.login(loginBody({ username, password, totp, needTotp, remember }, allowRemember))
      qc.setQueryData(['me'], res.user)
    } catch (err) {
      setShowPassword(false) // never leave a password on screen after a failed try
      if (err instanceof ApiError) {
        if (err.code === 'totp_required') {
          setNeedTotp(true)
        } else if (err.code === 'invalid_totp') {
          setError('That 2FA code is wrong. Check your authenticator app for a new code.')
        } else if (err.code === 'too_many_attempts') {
          setError('Too many failed attempts. Try again in 5 minutes.')
        } else if (err.code === 'invalid_credentials') {
          setError('Wrong username or password.')
        } else {
          setError(err.message)
        }
      } else {
        setError('Could not reach the server. Check your network connection.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center bg-bg px-4 py-10">
      <div className="w-full max-w-[380px]">
        <div className="mb-6 flex items-center gap-2.5">
          <svg viewBox="0 0 32 32" className="size-8" aria-hidden>
            <rect width="32" height="32" rx="7" fill="var(--primary)" />
            <circle cx="16" cy="16" r="5" fill="#fff" />
            <ellipse cx="16" cy="16" rx="11" ry="5.5" fill="none" stroke="#fff" strokeWidth="1.8" transform="rotate(-30 16 16)" />
          </svg>
          <div>
            <div className="text-lg font-semibold leading-tight">Orbit</div>
            <div className="text-xs text-subtle">Office network dashboard</div>
          </div>
        </div>
        <form onSubmit={submit} className="rounded-lg border border-border bg-surface p-6" noValidate>
          <h1 className="text-lg font-semibold">{needTotp ? '2-step verification' : 'Sign in'}</h1>
          <p className="mb-5 mt-0.5 text-sm text-muted">
            {needTotp ? 'Enter the 6-digit code from your authenticator app.' : 'Sign in with your Orbit account.'}
          </p>
          <div className="flex flex-col gap-4">
            {!needTotp ? (
              <>
                <Field label="Username">
                  {(p) => (
                    <Input
                      {...p}
                      autoComplete="username"
                      autoFocus
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      required
                    />
                  )}
                </Field>
                <Field label="Password">
                  {(p) => (
                    <PasswordInput
                      {...p}
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      shown={showPassword}
                      onShownChange={setShowPassword}
                      required
                    />
                  )}
                </Field>
                {allowRemember ? (
                  <Checkbox
                    checked={remember}
                    onCheckedChange={setRemember}
                    label={REMEMBER_LABEL}
                    description={rememberHint(options.data?.remember_days ?? 0, options.data?.remember_idle_days)}
                  />
                ) : null}
              </>
            ) : (
              <Field label="2FA code">
                {(p) => (
                  <Input
                    {...p}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    autoFocus
                    maxLength={6}
                    className="font-mono tracking-[0.3em]"
                    value={totp}
                    onChange={(e) => setTotp(e.target.value.replace(/\D/g, ''))}
                  />
                )}
              </Field>
            )}
            {error ? (
              <div role="alert" className="flex items-start gap-2 rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
                <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
                {error}
              </div>
            ) : null}
            <Button
              type="submit"
              variant="primary"
              size="lg"
              loading={busy}
              disabled={needTotp ? totp.length !== 6 : !username || !password}
              icon={<LockKeyhole />}
            >
              {needTotp ? 'Verify' : 'Sign in'}
            </Button>
            {needTotp ? (
              <Button
                variant="ghost"
                onClick={() => {
                  setNeedTotp(false)
                  setTotp('')
                  setError(null)
                }}
              >
                Back
              </Button>
            ) : null}
          </div>
        </form>
        <p className="mt-4 text-center text-xs text-subtle">Access from the office LAN or VPN only. Every action is logged.</p>
        {openedByIp() ? (
          <div className="mt-4 rounded-md border border-border bg-surface p-3">
            <SetupThisPc lead="Opened by IP address? This PC may not know the Orbit names yet, so https://orbit:8443 and remote view won't open here." />
          </div>
        ) : null}
      </div>
    </div>
  )
}
