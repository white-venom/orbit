import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Moon, ShieldCheck, Sun } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useTheme } from '@/lib/theme'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { KeyValue, PageHeader } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { RemoteControlCard } from '@/components/remote-settings-card'
import { RetentionCard } from '@/components/retention-settings-card'
import { SignInCard } from '@/components/sign-in-settings-card'
import { OutsideDoorCard } from '@/components/door-settings-card'
import { UninstallSettingsCard } from '@/components/uninstall-settings-card'

export function SettingsPage() {
  const { user } = useAuth()
  const { theme, setTheme } = useTheme()
  if (!user) return null
  const superAdmin = user.role === 'super_admin'
  // The subtitle names the cards this user really gets (2-step verification, Sign-in, Remote control and Data kept
  // are for super admins).
  const sections = ['Your account', 'theme', 'password']
  if (superAdmin || user.totp_enabled) sections.push('2-step verification')
  if (superAdmin) sections.push('sign-in', 'remote control', 'how long data is kept', 'the outside door', 'PC Helper uninstall')
  const description = `${sections.slice(0, -1).join(', ')} and ${sections[sections.length - 1]}.`
  return (
    <div className="mx-auto max-w-[900px]">
      <PageHeader title="Settings" description={description} />
      <div className="flex flex-col gap-4">
        {/* The two small cards side by side on wide screens: a shorter page, the bigger settings sooner. */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <Card>
            <CardHeader title="Account" />
            <CardBody>
              <KeyValue
                items={[
                  ['Name', user.full_name],
                  ['Username', user.username, true],
                  ['Designation', user.designation || '—'],
                  ['Role', user.role === 'super_admin' ? 'Super admin' : 'Staff'],
                ]}
              />
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Theme" />
            <CardBody className="flex flex-wrap gap-2">
              <Button variant={theme === 'light' ? 'primary' : 'secondary'} icon={<Sun />} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
                Light
              </Button>
              <Button variant={theme === 'dark' ? 'primary' : 'secondary'} icon={<Moon />} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
                Dark
              </Button>
            </CardBody>
          </Card>
        </div>
        <PasswordCard />
        {/* Optional 2-step verification is for super admins only. Anyone who still has it on can turn it off. */}
        {superAdmin || user.totp_enabled ? <TotpCard /> : null}
        {/* "Remember me on this computer" on the sign-in page: offered or not. */}
        {superAdmin ? <SignInCard /> : null}
        {/* Remote sessions for everyone: MeshCentral connection, consent per device type, link minutes. */}
        {superAdmin ? <RemoteControlCard /> : null}
        {/* How long each kind of history is kept before the nightly clean-up deletes it. */}
        {superAdmin ? <RetentionCard /> : null}
        {/* The outside door for PCs on other networks: off by default (office networks come by LAN cable). */}
        {superAdmin ? <OutsideDoorCard /> : null}
        {/* Request 147: removing PC Helper from a PC needs a one-time code unless this allows it. */}
        {superAdmin ? <UninstallSettingsCard /> : null}
      </div>
    </div>
  )
}

function PasswordCard() {
  const toast = useToast()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [touched, setTouched] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const m = useMutation({
    mutationFn: () => api.changePassword({ current_password: current, new_password: next }),
    onSuccess: () => {
      toast.success('Password changed. Other browsers have been logged out.')
      setCurrent('')
      setNext('')
      setConfirm('')
      setTouched(false)
      setErr(null)
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'wrong_password') setErr('Current password is wrong')
      else if (e instanceof ApiError && e.code === 'same_password') setErr('The new password must be different from the current one')
      else if (e instanceof ApiError && e.code === 'too_many_attempts') setErr('Too many wrong attempts. Try again in 5 minutes.')
      else setErr(e instanceof Error ? e.message : 'Something went wrong')
    },
  })
  const errors = {
    current: touched && !current ? 'Enter your current password' : null,
    next: touched && next.length < 10 ? 'At least 10 characters' : null,
    confirm: touched && confirm !== next ? 'Passwords do not match' : null,
  }
  return (
    <Card>
      <CardHeader title="Change password" />
      <CardBody>
        <form
          className="grid max-w-md grid-cols-1 gap-3"
          onSubmit={(e) => {
            e.preventDefault()
            setTouched(true)
            setErr(null)
            if (next.length >= 10 && confirm === next && current) m.mutate()
          }}
        >
          <Field label="Current password" error={errors.current}>
            {(p) => <PasswordInput {...p} autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />}
          </Field>
          <Field label="New password" error={errors.next}>
            {(p) => <PasswordInput {...p} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />}
          </Field>
          <Field label="Confirm new password" error={errors.confirm}>
            {(p) => <PasswordInput {...p} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
          </Field>
          {err ? (
            <p role="alert" className="text-sm text-crit">
              {err}
            </p>
          ) : null}
          <div>
            <Button type="submit" variant="primary" loading={m.isPending}>
              Change password
            </Button>
          </div>
        </form>
      </CardBody>
    </Card>
  )
}

function TotpCard() {
  const { user, refresh } = useAuth()
  const toast = useToast()
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null)
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState<string | null>(null)

  const start = useMutation({ mutationFn: api.totpSetup, onSuccess: setSetup, onError: (e) => setErr(e instanceof Error ? e.message : 'Something went wrong') })
  const enable = useMutation({
    mutationFn: () => api.totpEnable(code),
    onSuccess: async () => {
      toast.success('2-step verification turned on')
      setSetup(null)
      setCode('')
      await refresh()
    },
    onError: () => setErr('Wrong code. Enter the current code from the app.'),
  })
  // Turning it off needs the password and a current code (the same code field as the setup; only one form shows).
  const disable = useMutation({
    mutationFn: () => api.totpDisable(password, code),
    onSuccess: async () => {
      toast.success('2-step verification turned off')
      setPassword('')
      setCode('')
      await refresh()
    },
    onError: (e) => {
      setCode('')
      if (e instanceof ApiError && e.code === 'too_many_attempts') setErr('Too many wrong attempts. Try again in 5 minutes.')
      else if (e instanceof ApiError && e.code === 'invalid_totp') setErr('The code is wrong or already used. Wait for the next code.')
      else setErr('Wrong password')
    },
  })

  if (!user) return null
  return (
    <Card>
      <CardHeader
        title="2-step verification"
        actions={user.totp_enabled ? <StatusBadge status={{ kind: 'ok', label: 'On' }} /> : <StatusBadge status={{ kind: 'warn', label: 'Off' }} />}
      />
      <CardBody className="flex max-w-xl flex-col gap-3">
        <p className="text-sm text-muted">
          Optional extra protection for super admins. When it's on, sign-in asks for a code from an authenticator app
          (Google Authenticator, Microsoft Authenticator) as well as your password.
        </p>
        <p className="text-sm text-muted">
          Sensitive actions (changing the other super admin, agent updates, remote control) ask you to confirm it's you.
          With 2-step verification on, they ask for a code from the app instead of your password. Each code works only
          once.
        </p>
        {user.totp_enabled ? (
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              setErr(null)
              disable.mutate()
            }}
          >
            <Field label="Enter your password to turn it off" className="min-w-64 flex-1">
              {(p) => <PasswordInput {...p} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />}
            </Field>
            <Field label="6-digit code from the app" className="w-48">
              {(p) => (
                <Input
                  {...p}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={6}
                  className="font-mono tracking-[0.3em]"
                  value={code}
                  onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
                />
              )}
            </Field>
            <Button type="submit" variant="danger" loading={disable.isPending} disabled={!password || code.length !== 6}>
              Turn off
            </Button>
          </form>
        ) : setup ? (
          <div className="flex flex-col gap-3">
            <ol className="list-decimal pl-5 text-sm text-muted">
              <li>Open your authenticator app → "Add account" → "Enter a setup key".</li>
              <li>
                Account: <span className="font-mono text-text">Orbit ({user.username})</span>, key shown below.
              </li>
              <li>Enter the 6-digit code the app shows.</li>
            </ol>
            <div className="rounded-md bg-surface-2 px-3 py-2 font-mono text-base tracking-wider break-all select-all">{setup.secret}</div>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                setErr(null)
                enable.mutate()
              }}
            >
              <Field label="6-digit code" className="w-40">
                {(p) => (
                  <Input
                    {...p}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={6}
                    className="font-mono tracking-[0.3em]"
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
                  />
                )}
              </Field>
              <Button type="submit" variant="primary" loading={enable.isPending} disabled={code.length !== 6}>
                Verify & turn on
              </Button>
              <Button onClick={() => setSetup(null)}>Cancel</Button>
            </form>
          </div>
        ) : (
          <div>
            <Button variant="primary" icon={<ShieldCheck />} loading={start.isPending} onClick={() => start.mutate()}>
              Set up 2-step verification
            </Button>
          </div>
        )}
        {err ? (
          <p role="alert" className="text-sm text-crit">
            {err}
          </p>
        ) : null}
      </CardBody>
    </Card>
  )
}
