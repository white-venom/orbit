import { useMemo, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Plus, ShieldCheck, UserCog } from 'lucide-react'
import { usePermissionCatalog, useTree, useUsers } from '@/lib/queries'
import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { relativeTime, absoluteTime } from '@/lib/format'
import type { Branch, Permission, PermissionInfo, Role, Scope, User } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

const MAX_SUPER_ADMINS = 2

function scopeLabel(s: Scope, branches: Branch[]): string {
  if (s.all) return 'All branches'
  const names = [
    ...s.branch_ids.map((id) => branches.find((b) => b.id === id)?.name).filter(Boolean),
    ...s.room_ids
      .map((id) => {
        for (const b of branches) {
          const r = b.rooms.find((x) => x.id === id)
          if (r) return `${b.name} → ${r.name}`
        }
        return null
      })
      .filter(Boolean),
  ]
  return names.length ? names.join(', ') : 'Nothing'
}

export function StaffPage() {
  const users = useUsers()
  const tree = useTree()
  const { user: me } = useAuth()
  const [editing, setEditing] = useState<User | 'new' | null>(null)
  const [resetting, setResetting] = useState<User | null>(null)
  const branches = tree.data ?? []
  const superCount = users.data?.items.filter((u) => u.role === 'super_admin' && u.is_active).length ?? 0

  const cols: Column<User>[] = [
    {
      key: 'name',
      header: 'Name',
      sort: (u) => u.full_name,
      cell: (u) => (
        <span className="flex flex-col leading-tight">
          <span className="font-medium text-text">
            {u.full_name}
            {u.id === me?.id ? <span className="ml-1.5 text-xs font-normal text-subtle">(you)</span> : null}
          </span>
          <span className="font-mono text-xs text-subtle">{u.username}</span>
        </span>
      ),
    },
    { key: 'designation', header: 'Designation', sort: (u) => u.designation, cell: (u) => u.designation || '—' },
    {
      key: 'role',
      header: 'Role',
      sort: (u) => u.role,
      cell: (u) =>
        u.role === 'super_admin' ? (
          <StatusBadge status={{ kind: 'info', label: 'Super admin' }} />
        ) : (
          <span className="text-muted">Staff · {u.permissions.length} rights</span>
        ),
    },
    { key: 'scope', header: 'Access', cell: (u) => <span className="text-muted">{scopeLabel(u.scope, branches)}</span>, hideBelow: 'lg' },
    {
      key: '2fa',
      header: '2FA',
      cell: (u) => (u.totp_enabled ? <StatusBadge status={{ kind: 'ok', label: 'On' }} /> : <StatusBadge status={{ kind: 'warn', label: 'Off' }} />),
      hideBelow: 'md',
    },
    {
      key: 'active',
      header: 'Status',
      sort: (u) => (u.is_active ? 1 : 0),
      cell: (u) => (u.is_active ? <StatusBadge status={{ kind: 'ok', label: 'Active' }} /> : <StatusBadge status={{ kind: 'unknown', label: 'Disabled' }} />),
    },
    {
      key: 'last',
      header: 'Last login',
      align: 'right',
      sort: (u) => (u.last_login_at ? Date.parse(u.last_login_at) : null),
      cell: (u) => (
        <Tooltip content={absoluteTime(u.last_login_at)}>
          <span className="text-muted">{u.last_login_at ? relativeTime(u.last_login_at) : 'Never'}</span>
        </Tooltip>
      ),
      hideBelow: 'md',
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (u) => (
        <Tooltip content="Reset password">
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={`Reset password for ${u.username}`}
            onClick={(e) => {
              e.stopPropagation()
              setResetting(u)
            }}
          >
            <KeyRound />
          </Button>
        </Tooltip>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1400px]">
      <PageHeader
        title="Staff"
        description={`Staff banao, designation do, aur tick karke rights do. Super admins: ${superCount}/${MAX_SUPER_ADMINS}.`}
        actions={
          <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
            Add staff
          </Button>
        }
      />
      <Card>
        {users.isError && !users.data ? (
          <ErrorState error={users.error} onRetry={() => void users.refetch()} />
        ) : (
          <DataTable
            caption="Staff"
            rows={users.data?.items}
            loading={users.isLoading}
            columns={cols}
            rowKey={(u) => u.id}
            onRowClick={(u) => setEditing(u)}
            initialSort={{ key: 'role', dir: 'desc' }}
            empty={<EmptyState icon={<UserCog />} title="Abhi koi staff nahi" />}
          />
        )}
      </Card>
      {editing ? (
        <UserDialog
          key={editing === 'new' ? 'new' : editing.id}
          user={editing === 'new' ? null : editing}
          branches={branches}
          superCount={superCount}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {resetting ? <ResetPasswordDialog user={resetting} onClose={() => setResetting(null)} /> : null}
    </div>
  )
}

function groupBy(perms: PermissionInfo[]): [string, PermissionInfo[]][] {
  const m = new Map<string, PermissionInfo[]>()
  for (const p of perms) m.set(p.group, [...(m.get(p.group) ?? []), p])
  return [...m.entries()]
}

function UserDialog({
  user,
  branches,
  superCount,
  onClose,
}: {
  user: User | null
  branches: Branch[]
  superCount: number
  onClose: () => void
}) {
  const isNew = user === null
  const { user: me } = useAuth()
  const isSelf = user?.id === me?.id
  const catalog = usePermissionCatalog()
  const qc = useQueryClient()
  const toast = useToast()

  const [fullName, setFullName] = useState(user?.full_name ?? '')
  const [username, setUsername] = useState(user?.username ?? '')
  const [designation, setDesignation] = useState(user?.designation ?? '')
  const [role, setRole] = useState<Role>(user?.role ?? 'staff')
  const [password, setPassword] = useState('')
  const [perms, setPerms] = useState<Set<Permission>>(new Set(user?.permissions ?? ['devices.view']))
  const [scope, setScope] = useState<Scope>(user?.scope ?? { all: true, branch_ids: [], room_ids: [] })
  const [active, setActive] = useState(user?.is_active ?? true)
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)

  const superLimitHit = role === 'super_admin' && user?.role !== 'super_admin' && superCount >= MAX_SUPER_ADMINS
  const errors = {
    fullName: touched && !fullName.trim() ? 'Naam zaroori hai' : null,
    username: touched && !/^[a-z0-9._-]{3,32}$/i.test(username.trim()) ? '3–32 letters/numbers, bina space' : null,
    password: touched && isNew && password.length < 10 ? 'Kam se kam 10 characters' : null,
    scope: touched && role === 'staff' && !scope.all && scope.branch_ids.length + scope.room_ids.length === 0 ? 'Kam se kam ek branch ya room chuno' : null,
  }
  const valid = !Object.values(errors).some(Boolean) && fullName.trim() && /^[a-z0-9._-]{3,32}$/i.test(username.trim()) && (!isNew || password.length >= 10)

  const m = useMutation({
    mutationFn: () => {
      const body = {
        full_name: fullName.trim(),
        designation: designation.trim(),
        role,
        permissions: [...perms],
        scope: role === 'super_admin' ? { all: true, branch_ids: [], room_ids: [] } : scope,
      }
      return isNew
        ? api.createUser({ ...body, username: username.trim(), password })
        : api.updateUser(user.id, { ...body, is_active: active })
    },
    onSuccess: (u) => {
      toast.success(isNew ? `${u.full_name} ka account ban gaya` : `${u.full_name} update ho gaya`)
      void qc.invalidateQueries({ queryKey: ['users'] })
      if (isSelf) void qc.invalidateQueries({ queryKey: ['me'] })
      onClose()
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'super_admin_limit') setServerError('Sirf 2 super admin ho sakte hain.')
      else setServerError(e instanceof Error ? e.message : 'Save nahi hua')
    },
  })

  const grouped = useMemo(() => groupBy(catalog.data ?? []), [catalog.data])

  function togglePerm(p: Permission, v: boolean) {
    setPerms((s) => {
      const n = new Set(s)
      if (v) n.add(p)
      else n.delete(p)
      return n
    })
  }
  function toggleScope(kind: 'branch_ids' | 'room_ids', id: number, v: boolean) {
    setScope((s) => ({ ...s, [kind]: v ? [...s[kind], id] : s[kind].filter((x) => x !== id) }))
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={isNew ? 'Add staff' : `Edit ${user.full_name}`}
      description={isNew ? 'Naya login banao aur sirf zaroori rights do.' : undefined}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            loading={m.isPending}
            disabled={superLimitHit}
            onClick={() => {
              setTouched(true)
              setServerError(null)
              if (valid && !errors.scope) m.mutate()
            }}
          >
            {isNew ? 'Create account' : 'Save changes'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-5">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Full name" error={errors.fullName}>
            {(p) => <Input {...p} value={fullName} onChange={(e) => setFullName(e.target.value)} autoFocus={isNew} />}
          </Field>
          <Field label="Designation" help="Jaise: IT Executive, Accounts Head">
            {(p) => <Input {...p} value={designation} onChange={(e) => setDesignation(e.target.value)} />}
          </Field>
          <Field label="Username" error={errors.username} help={isNew ? undefined : 'Username badal nahi sakte'}>
            {(p) => (
              <Input {...p} className="font-mono" value={username} disabled={!isNew} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
            )}
          </Field>
          {isNew ? (
            <Field label="Temporary password" error={errors.password} help="Min 10 characters. Pehle login pe badalne ko bolo.">
              {(p) => <Input {...p} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />}
            </Field>
          ) : (
            <Field label="Role">
              {(p) => (
                <NativeSelect {...p} value={role} disabled={isSelf} onChange={(e) => setRole(e.target.value as Role)}>
                  <option value="staff">Staff</option>
                  <option value="super_admin">Super admin</option>
                </NativeSelect>
              )}
            </Field>
          )}
          {isNew ? (
            <Field label="Role">
              {(p) => (
                <NativeSelect {...p} value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  <option value="staff">Staff</option>
                  <option value="super_admin">Super admin</option>
                </NativeSelect>
              )}
            </Field>
          ) : null}
        </div>

        {superLimitHit ? (
          <p className="rounded-md bg-warn-soft px-3 py-2 text-sm text-warn">
            Pehle se {MAX_SUPER_ADMINS} super admin hain. Naya banane ke liye pehle kisi ek ko staff banao.
          </p>
        ) : null}

        {role === 'super_admin' ? (
          <div className="flex items-start gap-2 rounded-md bg-info-soft px-3 py-2 text-sm text-info">
            <ShieldCheck className="mt-0.5 size-4 shrink-0" aria-hidden />
            Super admin ke paas saare rights aur saari branches ka access hota hai, aur wo staff manage kar sakta hai.
          </div>
        ) : (
          <>
            <fieldset>
              <legend className="mb-2 text-sm font-medium">Rights</legend>
              {catalog.isLoading ? (
                <p className="text-sm text-subtle">Loading…</p>
              ) : (
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  {grouped.map(([group, items]) => (
                    <div key={group} className="flex flex-col gap-2 rounded-md border border-border p-3">
                      <div className="text-xs font-medium uppercase tracking-[0.04em] text-muted">{group}</div>
                      {items.map((p) => (
                        <Checkbox
                          key={p.key}
                          checked={perms.has(p.key)}
                          onCheckedChange={(v) => togglePerm(p.key, v)}
                          label={p.label}
                          description={p.phase > 1 ? `Phase ${p.phase} mein chalu hoga` : undefined}
                        />
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </fieldset>

            <fieldset>
              <legend className="mb-2 text-sm font-medium">Kaunsi branches / rooms dekh sakta hai</legend>
              <Checkbox
                checked={scope.all}
                onCheckedChange={(v) => setScope((s) => ({ ...s, all: v }))}
                label="All branches"
                description="Naye branches bhi apne aap mil jayenge"
              />
              {!scope.all ? (
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  {branches.map((b) => {
                    const whole = scope.branch_ids.includes(b.id)
                    return (
                      <div key={b.id} className="flex flex-col gap-1.5 rounded-md border border-border p-3">
                        <Checkbox checked={whole} onCheckedChange={(v) => toggleScope('branch_ids', b.id, v)} label={<span className="font-medium">{b.name}</span>} description="Poori branch" />
                        {!whole ? (
                          <div className="ml-6 flex flex-col gap-1.5">
                            {b.rooms.map((r) => (
                              <Checkbox
                                key={r.id}
                                checked={scope.room_ids.includes(r.id)}
                                onCheckedChange={(v) => toggleScope('room_ids', r.id, v)}
                                label={r.name}
                              />
                            ))}
                          </div>
                        ) : null}
                      </div>
                    )
                  })}
                </div>
              ) : null}
              {errors.scope ? <p className="mt-2 text-xs text-crit">{errors.scope}</p> : null}
            </fieldset>
          </>
        )}

        {!isNew ? (
          <Checkbox
            checked={active}
            disabled={isSelf}
            onCheckedChange={setActive}
            label="Account active"
            description={isSelf ? 'Apna khud ka account disable nahi kar sakte' : 'Band karne pe ye user login nahi kar payega'}
          />
        ) : null}

        {serverError ? (
          <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            {serverError}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

function ResetPasswordDialog({ user, onClose }: { user: User; onClose: () => void }) {
  const [pw, setPw] = useState('')
  const [touched, setTouched] = useState(false)
  const toast = useToast()
  const m = useMutation({
    mutationFn: () => api.resetPassword(user.id, pw),
    onSuccess: () => {
      toast.success(`${user.full_name} ka password reset ho gaya`)
      onClose()
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Reset nahi hua'),
  })
  const error = touched && pw.length < 10 ? 'Kam se kam 10 characters' : null
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Reset password for ${user.full_name}?`}
      description="Naya temporary password do aur user ko bolo login karke badal le."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            loading={m.isPending}
            onClick={() => {
              setTouched(true)
              if (pw.length >= 10) m.mutate()
            }}
          >
            Reset password
          </Button>
        </>
      }
    >
      <Field label="New password" error={error}>
        {(p) => <Input {...p} type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} autoFocus />}
      </Field>
    </Dialog>
  )
}
