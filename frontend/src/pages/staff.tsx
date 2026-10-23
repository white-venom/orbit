import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, LockKeyhole, Plus, ShieldCheck, UserCog } from 'lucide-react'
import { usePermissionCatalog, useTree, useUsers } from '@/lib/queries'
import { api, ApiError } from '@/lib/api'
import { SETUP_SCRIPT_URL } from '@/lib/setup-this-pc'
import { dashboardPcApi } from '@/lib/dashboard-pcs'
import { useAuth } from '@/lib/auth'
import { relativeTime, absoluteTime } from '@/lib/format'
import { hidePasswords } from '@/lib/hide-passwords'
import { isStepUpCancelled } from '@/lib/step-up'
import { groupRights, needsConfirmation, rightPhaseNote, staffChanges } from '@/lib/staff'
import type { Branch, Permission, Role, Scope, User } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { OverflowList } from '@/components/overflow-list'
import { PcPicker } from '@/components/pc-picker'
import { ExportButton } from '@/components/export/export-button'

const MAX_SUPER_ADMINS = 2

function scopeNames(s: Scope, branches: Branch[]): string[] {
  if (s.all) return ['All branches']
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
  return names.length ? (names as string[]) : ['Nothing']
}

export function StaffPage() {
  const users = useUsers()
  const tree = useTree()
  const catalog = usePermissionCatalog()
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
          // "5 rights" opens the list of those rights, without opening the edit dialog.
          <span className="inline-flex items-center gap-1 text-muted">
            Staff ·{' '}
            {u.permissions.length === 0 ? (
              <span className="text-subtle">no rights</span>
            ) : (
              <OverflowList
                items={u.permissions.map((p) => {
                  const info = catalog.data?.find((c) => c.key === p)
                  return { key: p, label: info?.label ?? p, detail: info?.group }
                })}
                shown={0}
                noun={['right', 'rights']}
                title={`Rights of ${u.full_name || u.username}`}
              />
            )}
          </span>
        ),
    },
    {
      key: 'scope',
      header: 'Access',
      cell: (u) => (
        <span className="block max-w-[280px] text-muted">
          <OverflowList
            items={scopeNames(u.scope, branches).map((n) => ({ key: n, label: n }))}
            shown={2}
            noun={['branch or room', 'branches and rooms']}
            title={`What ${u.full_name || u.username} can see`}
          />
        </span>
      ),
      hideBelow: 'lg',
    },
    {
      key: '2fa',
      header: '2FA',
      // Optional and super-admin only, so "Off" is neutral and staff rows show a dash.
      cell: (u) =>
        u.totp_enabled ? (
          <StatusBadge status={{ kind: 'ok', label: 'On' }} />
        ) : u.role === 'super_admin' ? (
          <StatusBadge status={{ kind: 'unknown', label: 'Off' }} />
        ) : (
          <span className="text-subtle">—</span>
        ),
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
      cell: (u) =>
        u.id === me?.id ? (
          <Tooltip content="Change your own password in Settings">
            <span role="img" className="inline-flex size-7 items-center justify-center text-subtle" aria-label="Change your own password in Settings">
              <KeyRound className="size-4 opacity-40" />
            </span>
          </Tooltip>
        ) : (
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
        description={`Create staff accounts, set their designation and choose their rights. Super admins: ${superCount}/${MAX_SUPER_ADMINS}.`}
        actions={
          <>
            <ExportButton page="staff" />
            <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
              Add staff
            </Button>
          </>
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
            empty={<EmptyState icon={<UserCog />} title="No staff yet" />}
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
  // Request 152: "Their PC(s)": Dashboard PCs set for this person (super admins; the same setting as Admin > Dashboard PCs).
  const mayPickPcs = me?.role === 'super_admin'
  const theirPcs = useQuery({
    queryKey: ['dashboard-pc-candidates', user?.id ?? 0],
    queryFn: () => dashboardPcApi.candidates('', user?.id),
    enabled: mayPickPcs,
  })
  const initialPcs = useMemo(
    () => new Set(isNew ? [] : (theirPcs.data ?? []).filter((c) => c.on).map((c) => c.id)),
    [isNew, theirPcs.data],
  )
  const [pcs, setPcs] = useState<Set<number> | null>(null)
  const pickedPcs = pcs ?? initialPcs
  const [pcSearch, setPcSearch] = useState('')
  const pcRows = useMemo(() => {
    const n = pcSearch.trim().toLowerCase()
    const rows = (theirPcs.data ?? []).filter((c) => !n || c.hostname.toLowerCase().includes(n) || (c.primary_ip ?? '').includes(n))
    return [...rows.filter((c) => pickedPcs.has(c.id)), ...rows.filter((c) => !pickedPcs.has(c.id))]
  }, [theirPcs.data, pcSearch, pickedPcs])

  const superLimitHit = role === 'super_admin' && user?.role !== 'super_admin' && superCount >= MAX_SUPER_ADMINS
  const errors = {
    fullName: touched && !fullName.trim() ? 'Name is required' : null,
    username: touched && !/^[a-z0-9._-]{3,32}$/i.test(username.trim()) ? '3–32 letters or numbers, no spaces' : null,
    password: touched && isNew && password.length < 10 ? 'At least 10 characters' : null,
    scope: touched && role === 'staff' && !scope.all && scope.branch_ids.length + scope.room_ids.length === 0 ? 'Choose at least one branch or room' : null,
  }
  const valid = !Object.values(errors).some(Boolean) && fullName.trim() && /^[a-z0-9._-]{3,32}$/i.test(username.trim()) && (!isNew || password.length >= 10)

  // A change to another super admin (or making someone one) asks "confirm it's you" when saving (lib/api.ts).
  const confirmFirst = needsConfirmation(user, me?.id, role)

  const m = useMutation({
    mutationFn: async () => {
      const body = {
        full_name: fullName.trim(),
        designation: designation.trim(),
        role,
        permissions: [...perms],
        scope: role === 'super_admin' ? { all: true, branch_ids: [], room_ids: [] } : scope,
      }
      const u = await (isNew
        ? api.createUser({ ...body, username: username.trim(), password })
        : // Only what really changed: saving a super admin's name never sends rights or access.
          api.updateUser(user.id, staffChanges(user, { ...body, is_active: active })))
      // Their PC(s): one "Confirm it's you" for the save (lib/api.ts). The account is saved even if this fails.
      const add = [...pickedPcs].filter((id) => !initialPcs.has(id))
      const drop = [...initialPcs].filter((id) => !pickedPcs.has(id))
      try {
        if (add.length) await dashboardPcApi.bulk(add, true, u.id)
        if (drop.length) await dashboardPcApi.bulk(drop, false)
        if (add.length || drop.length) void qc.invalidateQueries({ queryKey: ['dashboard-pcs'] })
      } catch (e) {
        if (!isStepUpCancelled(e)) toast.error(`Their PC(s) not saved: ${e instanceof Error ? e.message : 'error'}`)
      }
      return u
    },
    onSuccess: (u) => {
      if (isNew) {
        // Request 152: a PC opening Orbit for the first time needs the Orbit names and certificate once.
        toast.success(
          `Account created for ${u.full_name}. Their PC needs Orbit set up once: PC Helper with "Make this PC ready for the dashboard", or the "Set up this PC" script.`,
          {
            durationMs: 20_000,
            action: {
              label: 'Copy setup link',
              onClick: () => void navigator.clipboard?.writeText(`${window.location.origin}${SETUP_SCRIPT_URL}`).catch(() => undefined),
            },
          },
        )
      } else {
        toast.success(`${u.full_name} updated`)
      }
      void qc.invalidateQueries({ queryKey: ['users'] })
      if (isSelf) void qc.invalidateQueries({ queryKey: ['me'] })
      onClose()
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'super_admin_limit') setServerError('There can be at most 2 super admins.')
      else if (isStepUpCancelled(e)) setServerError('Not saved. Changes to a super admin account need your password.')
      else setServerError(e instanceof Error ? e.message : 'Could not save')
    },
  })

  const grouped = useMemo(() => groupRights(catalog.data ?? []), [catalog.data])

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
      description={isNew ? 'Create a login and give only the rights this person needs.' : undefined}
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
              hidePasswords()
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
          <Field label="Designation" help="For example: IT Executive, Accounts Head">
            {(p) => <Input {...p} value={designation} onChange={(e) => setDesignation(e.target.value)} />}
          </Field>
          <Field label="Username" error={errors.username} help={isNew ? undefined : 'Username cannot be changed'}>
            {(p) => (
              <Input {...p} className="font-mono" value={username} disabled={!isNew} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
            )}
          </Field>
          {isNew ? (
            <Field label="Temporary password" error={errors.password} help="At least 10 characters. They must choose their own at first sign-in.">
              {(p) => <PasswordInput {...p} value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />}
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
            There are already {MAX_SUPER_ADMINS} super admins. Change one of them to staff first.
          </p>
        ) : null}

        {mayPickPcs ? (
          <fieldset>
            <legend className="mb-1 text-sm font-medium">Their PC(s)</legend>
            <p className="mb-2 text-xs text-muted">
              Optional. Orbit makes these PCs ready for the dashboard: the Orbit names and the Orbit certificate. A PC can be shared by
              several people.
            </p>
            <Input
              className="mb-2"
              placeholder="Search PC name or IP"
              aria-label="Search their PCs"
              value={pcSearch}
              onChange={(e) => setPcSearch(e.target.value)}
            />
            <PcPicker rows={pcRows} picked={pickedPcs} onChange={setPcs} loading={theirPcs.isLoading} />
          </fieldset>
        ) : null}

        {role === 'super_admin' ? (
          <div className="flex items-start gap-2 rounded-md bg-info-soft px-3 py-2 text-sm text-info">
            <ShieldCheck className="mt-0.5 size-4 shrink-0" aria-hidden />
            Super admins have every right, access to all branches, and can manage staff.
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
                          description={rightPhaseNote(p.phase)}
                        />
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </fieldset>

            <fieldset>
              <legend className="mb-2 text-sm font-medium">Branches and rooms this person can see</legend>
              <Checkbox
                checked={scope.all}
                onCheckedChange={(v) => setScope((s) => ({ ...s, all: v }))}
                label="All branches"
                description="Includes branches added later"
              />
              {!scope.all ? (
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  {branches.map((b) => {
                    const whole = scope.branch_ids.includes(b.id)
                    return (
                      <div key={b.id} className="flex flex-col gap-1.5 rounded-md border border-border p-3">
                        <Checkbox checked={whole} onCheckedChange={(v) => toggleScope('branch_ids', b.id, v)} label={<span className="font-medium">{b.name}</span>} description="Whole branch" />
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
            description={isSelf ? 'You cannot disable your own account' : 'Disabled users cannot log in'}
          />
        ) : null}

        {confirmFirst ? (
          <p className="flex items-start gap-2 text-sm text-muted">
            <LockKeyhole className="mt-0.5 size-4 shrink-0" aria-hidden />
            {isNew
              ? 'Creating a super admin asks for your password first. The other super admin sees it on the Overview.'
              : 'Saving changes to a super admin account asks for your password first. The change shows on the Overview.'}
          </p>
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

/**
 * Resetting someone else's password is as strict as changing your own:
 * the admin re-enters their own password, the new password is typed twice,
 * and the user is logged out everywhere. Your own password is changed in Settings instead.
 */
function ResetPasswordDialog({ user, onClose }: { user: User; onClose: () => void }) {
  const [pw, setPw] = useState('')
  const [confirm, setConfirm] = useState('')
  const [adminPw, setAdminPw] = useState('')
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const toast = useToast()
  const m = useMutation({
    mutationFn: () => api.resetPassword(user.id, { new_password: pw, admin_password: adminPw }),
    onSuccess: () => {
      toast.success(`Password reset for ${user.full_name}. They have been logged out everywhere.`)
      onClose()
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'wrong_password') setServerError('Your password is wrong.')
      else if (e instanceof ApiError && e.code === 'too_many_attempts') setServerError('Too many wrong attempts. Try again in 5 minutes.')
      else setServerError(e instanceof Error ? e.message : 'Could not reset the password')
    },
  })
  const errors = {
    pw: touched && pw.length < 10 ? 'At least 10 characters' : null,
    confirm: touched && confirm !== pw ? 'Passwords do not match' : null,
    adminPw: touched && !adminPw ? 'Enter your own password to confirm it is you' : null,
  }
  const valid = pw.length >= 10 && confirm === pw && !!adminPw
  function submit() {
    setTouched(true)
    setServerError(null)
    hidePasswords() // Reset password sits in the footer, outside the form
    if (valid) m.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Reset password for ${user.full_name}?`}
      description="Set a temporary password. The user is logged out everywhere and must choose a new password at next sign-in."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={m.isPending} onClick={submit}>
            Reset password
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field label="New password" error={errors.pw}>
          {(p) => <PasswordInput {...p} autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} autoFocus />}
        </Field>
        <Field label="Confirm new password" error={errors.confirm}>
          {(p) => <PasswordInput {...p} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
        </Field>
        <div className="border-t border-border pt-4">
          <p className="mb-3 text-sm text-muted">Confirm it's you</p>
          <Field label="Your password" error={errors.adminPw}>
            {(p) => (
              <PasswordInput {...p} autoComplete="current-password" value={adminPw} onChange={(e) => setAdminPw(e.target.value)} />
            )}
          </Field>
        </div>
        {serverError ? (
          <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            {serverError}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}
