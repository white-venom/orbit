import { useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Database, DoorOpen, KeyRound, LogIn, Moon, MonitorSmartphone, Palette, Search, ShieldCheck, Sun, Trash2, User } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { signInApi } from '@/lib/sign-in'
import { remoteApi } from '@/lib/remote'
import { retentionApi } from '@/lib/retention'
import { useUninstallSettings } from '@/lib/agent-uninstall'
import { useDoorSettings } from '@/lib/door'
import {
  accountSummary,
  doorSummary,
  formatOpen,
  matchSections,
  passwordSummary,
  readStoredOpen,
  remoteSummary,
  resolveOpen,
  retentionSummary,
  signInSummary,
  themeSummary,
  totpSummary,
  uninstallSummary,
  visibleSections,
  writeStoredOpen,
  type SettingsSectionId,
} from '@/lib/settings-sections'
import { CollapsibleSection } from '@/components/ui/collapsible-section'
import { useAuth } from '@/lib/auth'
import { useTheme } from '@/lib/theme'
import { Card, CardBody, CardHeader, CardModeContext } from '@/components/ui/card'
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

const ICONS: Record<SettingsSectionId, ReactNode> = {
  account: <User />,
  theme: <Palette />,
  password: <KeyRound />,
  '2fa': <ShieldCheck />,
  signin: <LogIn />,
  remote: <MonitorSmartphone />,
  retention: <Database />,
  door: <DoorOpen />,
  uninstall: <Trash2 />,
}

export function SettingsPage() {
  const { user } = useAuth()
  const { theme, setTheme } = useTheme()
  const [params, setParams] = useSearchParams()
  const [stored, setStored] = useState<SettingsSectionId[]>(readStoredOpen)
  const [query, setQuery] = useState('')
  // Sections the person closed while a search had opened them.
  const [dismissed, setDismissed] = useState<SettingsSectionId[]>([])
  const superAdmin = user?.role === 'super_admin'
  // The one-line states come from the same queries the cards use (shared cache); only super admins read them.
  const uninstall = useUninstallSettings(!!superAdmin)
  const door = useDoorSettings(!!superAdmin)
  const signIn = useQuery({ queryKey: ['auth-options'], queryFn: signInApi.options, enabled: !!superAdmin })
  const remote = useQuery({ queryKey: ['remote-settings'], queryFn: remoteApi.settings, enabled: !!superAdmin })
  const retention = useQuery({ queryKey: ['retention-settings'], queryFn: retentionApi.get, enabled: !!superAdmin })
  if (!user) return null

  const visible = visibleSections(!!superAdmin, user.totp_enabled)
  const summaries: Record<SettingsSectionId, string> = {
    account: accountSummary(user.full_name, user.role),
    theme: themeSummary(theme),
    password: passwordSummary(),
    '2fa': totpSummary(user.totp_enabled),
    signin: signInSummary(signIn.data?.allow_remember),
    remote: remoteSummary(remote.data),
    retention: retentionSummary(retention.data),
    door: doorSummary(door.data?.enabled),
    uninstall: uninstallSummary(uninstall.data?.open),
  }
  const searching = query.trim().length > 0
  const shown = matchSections(query, visible, summaries)
  const openIds = resolveOpen(params.get('open'), stored, visible)
  const isOpen = (id: SettingsSectionId) => (searching ? !dismissed.includes(id) : openIds.includes(id))
  const toggle = (id: SettingsSectionId, open: boolean) => {
    if (searching) {
      setDismissed((d) => (open ? d.filter((x) => x !== id) : [...d, id]))
      return
    }
    const next = open ? [...openIds, id] : openIds.filter((x) => x !== id)
    writeStoredOpen(next)
    setStored(next)
    setParams(
      (p) => {
        const n = new URLSearchParams(p)
        n.set('open', formatOpen(next))
        return n
      },
      { replace: true },
    )
  }
  const body = (id: SettingsSectionId): ReactNode => {
    switch (id) {
      case 'account':
        return (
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
        )
      case 'theme':
        return (
          <CardBody className="flex flex-wrap gap-2">
            <Button variant={theme === 'light' ? 'primary' : 'secondary'} icon={<Sun />} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              Light
            </Button>
            <Button variant={theme === 'dark' ? 'primary' : 'secondary'} icon={<Moon />} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              Dark
            </Button>
          </CardBody>
        )
      case 'password':
        return <PasswordCard />
      case '2fa':
        // Optional 2-step verification is for super admins only. Anyone who still has it on can turn it off.
        return <TotpCard />
      case 'signin':
        // "Remember me on this computer" on the sign-in page: offered or not.
        return <SignInCard />
      case 'remote':
        // Remote sessions for everyone: MeshCentral connection, consent per device type, link minutes.
        return <RemoteControlCard />
      case 'retention':
        // How long each kind of history is kept before the nightly clean-up deletes it.
        return <RetentionCard />
      case 'door':
        // The outside door for PCs on other networks: off by default (office networks come by LAN cable).
        return <OutsideDoorCard />
      case 'uninstall':
        // Request 147: removing PC Helper from a PC needs a one-time code unless this allows it.
        return <UninstallSettingsCard />
    }
  }
  return (
    <div className="mx-auto max-w-[900px]">
      <PageHeader title="Settings" description="Click a heading to open it." />
      <div className="flex flex-col gap-3">
        <div className="relative max-w-sm">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted" aria-hidden />
          <Input
            type="search"
            aria-label="Search settings"
            placeholder="Search settings"
            className="pl-8"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setDismissed([])
            }}
          />
        </div>
        {shown.length === 0 ? <p className="text-sm text-muted">No setting matches "{query.trim()}".</p> : null}
        {shown.map((s) => (
          <CollapsibleSection
            key={s.id}
            id={`settings-${s.id}`}
            title={s.title}
            icon={ICONS[s.id]}
            summary={summaries[s.id]}
            open={isOpen(s.id)}
            onOpenChange={(o) => toggle(s.id, o)}
          >
            <CardModeContext.Provider value="bare">{body(s.id)}</CardModeContext.Provider>
          </CollapsibleSection>
        ))}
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
