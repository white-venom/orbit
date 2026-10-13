// Staff accounts (super admins only): designation, role, rights, what they can see, 2-step sign-in and last sign-in.
// Never passwords or secrets.
import { api } from '@/lib/api'
import type { Branch, PermissionInfo, Scope, User } from '@/lib/types'
import { defineSpec, list, section, status, text, time } from '../fields'

type StaffRow = User & { scopeText: string; rightsText: string }

interface StaffData {
  users: User[]
  catalog: PermissionInfo[]
  branches: Branch[]
}

function scopeText(s: Scope, branches: Branch[]): string {
  if (s.all) return 'All branches'
  const names: string[] = [
    ...s.branch_ids.map((id) => branches.find((b) => b.id === id)?.name).filter((n): n is string => !!n),
    ...s.room_ids
      .map((id) => {
        for (const b of branches) {
          const r = b.rooms.find((x) => x.id === id)
          if (r) return `${b.name} → ${r.name}`
        }
        return null
      })
      .filter((n): n is string => !!n),
  ]
  return names.length ? names.join(', ') : 'Nothing'
}

export const spec = defineSpec<StaffData>({
  page: 'staff',
  title: 'Staff',
  load: async () => {
    const [users, catalog, branches] = await Promise.all([
      api.users(),
      api.permissions().catch(() => [] as PermissionInfo[]),
      api.tree().catch(() => [] as Branch[]),
    ])
    return { users: users.items, catalog, branches }
  },
  sections: [
    section<StaffData, StaffRow>({
      key: 'staff',
      title: 'Staff accounts',
      superOnly: true,
      rows: (d) =>
        [...d.users]
          .sort((a, b) => (a.role === b.role ? a.full_name.localeCompare(b.full_name) : a.role === 'super_admin' ? -1 : 1))
          .map((u) => ({
            ...u,
            scopeText: scopeText(u.scope, d.branches),
            rightsText:
              u.role === 'super_admin'
                ? 'Every right'
                : list(u.permissions.map((p) => d.catalog.find((c) => c.key === p)?.label ?? p)) ?? 'No rights',
          })),
      fields: [
        text('name', 'Name', (u) => u.full_name, { width: 'wide' }),
        text('username', 'Username', (u) => u.username),
        text('designation', 'Designation', (u) => u.designation),
        text('role', 'Role', (u) => (u.role === 'super_admin' ? 'Super admin' : 'Staff'), { width: 'narrow' }),
        status('active', 'Status', (u) => (u.is_active ? { kind: 'ok', label: 'Active' } : { kind: 'unknown', label: 'Disabled' })),
        text('scope', 'Access', (u) => u.scopeText, { width: 'wide' }),
        text('rights', 'Rights', (u) => u.rightsText, { width: 'wide', optional: true }),
        status('2fa', '2-step sign-in', (u) =>
          u.totp_enabled ? { kind: 'ok', label: 'On' } : u.role === 'super_admin' ? { kind: 'unknown', label: 'Off' } : null,
        ),
        time('last', 'Last sign-in', (u) => u.last_login_at),
        time('created', 'Created', (u) => u.created_at, { optional: true }),
      ],
      empty: 'No staff yet.',
    }),
  ],
})
