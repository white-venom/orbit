import { useEffect, useState, type ComponentType } from 'react'
import { matchPath, NavLink, Outlet, useLocation } from 'react-router-dom'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import {
  ChevronDown,
  PanelLeftClose,
  PanelLeftOpen,
  AppWindow,
  Bell,
  Bug,
  Cable,
  CalendarClock,
  ClipboardList,
  Clock,
  FileCheck,
  KeyRound,
  ListChecks,
  MessageSquare,
  Package,
  RefreshCw,
  SquareTerminal,
  Globe,
  Inbox,
  LayoutDashboard,
  LogIn,
  LogOut,
  Map as MapIcon,
  MapPin,
  MapPinCheck,
  Menu,
  MonitorCheck,
  Moon,
  Network,
  PackageCheck,
  PackagePlus,
  Tags,
  ScrollText,
  Settings,
  ShieldAlert,
  ShieldBan,
  ShieldCheck,
  Sun,
  UserCog,
  Users,
  Waypoints,
  X,
} from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { cn } from '@/lib/utils'
import { apiGet } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useTheme } from '@/lib/theme'
import { usePending } from '@/lib/queries'
import { useAlertSummary } from '@/lib/alerts'
import { usePendingRequestCount } from '@/lib/restriction-requests'
import { useLiveStatus, useLiveUpdates } from '@/lib/live'
import { JOB_PERMS, RESTRICTION_PERMS } from '@/lib/control'
import type { Permission } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Tooltip } from '@/components/ui/tooltip'
import { useMedia } from '@/lib/use-media'
import { ResizeHandle, usePanel } from './resizable'

interface NavItem {
  to: string
  label: string
  icon: ComponentType<{ className?: string }>
  perm?: Permission
  /** Shown when the user has any one of these rights. */
  anyPerm?: Permission[]
  superOnly?: boolean
  badge?: 'pending' | 'alerts' | 'usb_requests'
}

const BADGE_LABEL: Record<NonNullable<NavItem['badge']>, string> = {
  pending: 'pending',
  alerts: 'pending',
  usb_requests: 'USB requests waiting for IT',
}

const NAV: { section?: string; items: NavItem[] }[] = [
  {
    items: [
      { to: '/', label: 'Overview', icon: LayoutDashboard },
      { to: '/devices', label: 'Devices', icon: MonitorCheck, perm: 'devices.view' },
      // Request 129: branches, rooms and devices as one diagram (pages/device-map.tsx).
      { to: '/map', label: 'Map', icon: MapIcon, perm: 'devices.view' },
      { to: '/placement', label: 'Placement', icon: MapPinCheck, perm: 'placement.view' },
      { to: '/pending', label: 'Pending', icon: Inbox, perm: 'devices.manage', badge: 'pending' },
      { to: '/rdp', label: 'RDP sessions', icon: Users, perm: 'rdp.view' },
      { to: '/logins', label: 'Login history', icon: LogIn, perm: 'devices.view' },
      { to: '/security', label: 'Security', icon: ShieldAlert, perm: 'devices.view' },
      { to: '/alerts', label: 'Alerts', icon: Bell, perm: 'alerts.view', badge: 'alerts' },
    ],
  },
  {
    section: 'Network',
    items: [
      { to: '/lines', label: 'Lines', icon: Cable, perm: 'lines.view' },
      { to: '/firewalls', label: 'Firewalls', icon: ShieldCheck, perm: 'firewalls.view' },
      { to: '/networks', label: 'Networks', icon: Waypoints, perm: 'networks.view' },
      { to: '/network-devices', label: 'Network devices', icon: Network, perm: 'networks.view' },
      { to: '/usage', label: 'Internet usage', icon: Globe, perm: 'devices.view' },
    ],
  },
  {
    section: 'Control',
    items: [
      { to: '/control/jobs', label: 'Jobs', icon: ListChecks, anyPerm: JOB_PERMS },
      { to: '/control/scripts', label: 'Scripts', icon: SquareTerminal, perm: 'scripts.run' },
      { to: '/control/software', label: 'Software', icon: Package, perm: 'software.install' },
      { to: '/control/power', label: 'Power schedules', icon: CalendarClock, perm: 'power.schedule' },
      { to: '/control/messages', label: 'Messages', icon: MessageSquare, perm: 'messages.send' },
      { to: '/control/windows-updates', label: 'Windows updates', icon: RefreshCw, perm: 'updates.install' },
      { to: '/control/restrictions', label: 'Restrictions', icon: ShieldBan, anyPerm: RESTRICTION_PERMS, badge: 'usb_requests' },
    ],
  },
  {
    section: 'Reports',
    items: [
      { to: '/reports/work-hours', label: 'Work hours', icon: Clock, perm: 'reports.work_hours' },
      { to: '/reports/app-usage', label: 'App usage', icon: AppWindow, perm: 'reports.app_usage' },
      { to: '/reports/copy-paste', label: 'Copy-paste', icon: ClipboardList, perm: 'reports.clipboard' },
      { to: '/reports/compliance', label: 'Compliance', icon: FileCheck, perm: 'reports.compliance' },
    ],
  },
  {
    section: 'Admin',
    items: [
      { to: '/admin/locations', label: 'Locations', icon: MapPin, perm: 'devices.manage' },
      { to: '/admin/install-codes', label: 'Install codes', icon: KeyRound, perm: 'devices.install' },
      { to: '/admin/staff', label: 'Staff', icon: UserCog, superOnly: true },
      { to: '/admin/categories', label: 'Categories', icon: Tags, superOnly: true },
      // Request 100: many PCs at once (pages/pc-helper-install.tsx).
      { to: '/admin/pc-helper', label: 'Install / update PC Helper', icon: PackagePlus, superOnly: true },
      { to: '/admin/agent-updates', label: 'Agent updates', icon: PackageCheck, superOnly: true },
      { to: '/admin/audit', label: 'Audit log', icon: ScrollText, perm: 'audit.view' },
      // Request 139: how to add Orbit to each antivirus's trusted list (pages/antivirus-guides.tsx).
      { to: '/admin/antivirus-guides', label: 'Antivirus guides', icon: ShieldAlert, perm: 'devices.view' },
      // Request 149: Orbit's own errors, without reading the server's log (pages/server-errors.tsx).
      // Request 152: PCs whose users open the dashboard (Orbit names + the Orbit certificate).
      { to: '/admin/dashboard-pcs', label: 'Dashboard PCs', icon: MonitorCheck, superOnly: true },
      { to: '/admin/server-errors', label: 'Server errors', icon: Bug, superOnly: true },
      { to: '/settings', label: 'Settings', icon: Settings },
    ],
  },
]

function OrbitMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden>
      <rect width="32" height="32" rx="7" fill="var(--primary)" />
      <circle cx="16" cy="16" r="5" fill="#fff" />
      <ellipse cx="16" cy="16" rx="11" ry="5.5" fill="none" stroke="#fff" strokeWidth="1.8" transform="rotate(-30 16 16)" />
    </svg>
  )
}

// The sections the user closed (Network, Control, Reports, Admin), kept in this browser only. Every section starts open.
const CLOSED_KEY = 'orbit.nav.closed'

function readClosed(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(CLOSED_KEY) ?? '[]')
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { can, isSuperAdmin } = useAuth()
  const { pathname } = useLocation()
  const [closed, setClosed] = useState<string[]>(readClosed)
  const toggle = (section: string) =>
    setClosed((xs) => {
      const next = xs.includes(section) ? xs.filter((x) => x !== section) : [...xs, section]
      try {
        localStorage.setItem(CLOSED_KEY, JSON.stringify(next))
      } catch {
        // private window or blocked storage: the choice just isn't remembered
      }
      return next
    })
  // Only ask for the pending count when the user may see it; otherwise every page load is a 403.
  const pending = usePending(can('devices.manage'))
  const pendingCount = can('devices.manage') ? (pending.data?.total ?? 0) : 0
  // The Alerts badge: open critical + warning (only asked when the user may see alerts).
  const alertCount = useAlertSummary(can('alerts.view')).data?.badge ?? 0
  // USB access requests waiting for IT: asked only by those who may answer them (like Pending: whoever can act on it).
  const mayDecide = can('restrictions.unlock')
  const usbCount = usePendingRequestCount(mayDecide)
  const usbRequestCount = mayDecide ? (usbCount.data?.pending ?? 0) : 0

  return (
    <nav aria-label="Main" className="relative flex flex-1 flex-col gap-4 overflow-y-auto px-2 py-3">
      {NAV.map((group, gi) => {
        const items = group.items.filter((i) =>
          i.superOnly ? isSuperAdmin : i.anyPerm ? i.anyPerm.some((p) => can(p)) : !i.perm || can(i.perm),
        )
        if (items.length === 0) return null
        const counts = { pending: pendingCount, alerts: alertCount, usb_requests: usbRequestCount }
        const section = group.section
        // A section opens and closes like a drop-down; the one holding the current page always stays open. With the
        // sidebar folded to icons there are no headings, so every icon shows.
        const holdsCurrent = items.some((i) => matchPath({ path: i.to, end: i.to === '/' }, pathname))
        const open = !section || collapsed || holdsCurrent || !closed.includes(section)
        const hiddenCount = open ? 0 : items.reduce((n, i) => n + (i.badge ? counts[i.badge] : 0), 0)
        const listId = `nav-section-${gi}`
        const links = items.map((item) => {
          const Icon = item.icon
          const count = item.badge ? counts[item.badge] : 0
          const link = (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === '/'}
              onClick={onNavigate}
              className={({ isActive }) =>
                cn(
                  'relative flex h-9 items-center gap-2.5 rounded-md px-2.5 text-base text-muted transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text',
                  isActive && 'bg-surface-2 font-medium text-text before:absolute before:inset-y-1.5 before:left-0 before:w-0.5 before:rounded-full before:bg-primary',
                  collapsed && 'justify-center px-0',
                )
              }
            >
              <Icon className="size-[18px] shrink-0" />
              {!collapsed ? <span className="flex-1 truncate">{item.label}</span> : <span className="sr-only">{item.label}</span>}
              {count > 0 ? (
                <span
                  className={cn(
                    'rounded-sm bg-warn-soft px-1.5 text-xs font-medium text-warn',
                    collapsed && 'absolute -right-0.5 -top-0.5 px-1',
                  )}
                  aria-label={`${count} ${item.badge ? BADGE_LABEL[item.badge] : 'pending'}`}
                  data-testid={item.badge ? `nav-badge-${item.badge}` : undefined}
                >
                  {count}
                </span>
              ) : null}
            </NavLink>
          )
          return collapsed ? (
            <Tooltip key={item.to} content={item.label} side="right">
              {link}
            </Tooltip>
          ) : (
            link
          )
        })
        return (
          <div key={gi} className="flex flex-col gap-0.5">
            {section && !collapsed ? (
              <button
                type="button"
                aria-expanded={open}
                aria-controls={listId}
                disabled={holdsCurrent}
                title={holdsCurrent ? 'The page you are on is in this section' : undefined}
                onClick={() => toggle(section)}
                className="flex items-center gap-1 rounded-md px-2.5 pb-1 text-left text-xs font-medium uppercase tracking-[0.04em] text-subtle hover:text-text disabled:cursor-default disabled:hover:text-subtle"
              >
                <span className="flex-1">{section}</span>
                {hiddenCount > 0 ? (
                  <span className="rounded-sm bg-warn-soft px-1.5 normal-case tracking-normal text-warn">{hiddenCount}</span>
                ) : null}
                <ChevronDown className={cn('size-3.5 shrink-0 transition-transform duration-[120ms]', !open && '-rotate-90')} aria-hidden />
              </button>
            ) : null}
            <div id={listId} className={cn('flex flex-col gap-0.5', !open && 'hidden')}>
              {links}
            </div>
          </div>
        )
      })}
    </nav>
  )
}

function UserMenu() {
  const { user, logout } = useAuth()
  // The server's version ("Orbit 0.2.6") at the bottom of the menu, so anyone can tell which build is running.
  const health = useQuery({
    queryKey: ['health'],
    queryFn: () => apiGet<{ version: string }>('/health'),
    staleTime: 10 * 60_000,
    enabled: !!user,
  })
  if (!user) return null
  const initials = (user.full_name || user.username)
    .split(/\s+/)
    .map((p) => p[0])
    .slice(0, 2)
    .join('')
    .toUpperCase()
  return (
    <Dropdown.Root>
      <Dropdown.Trigger asChild>
        <button
          className="flex items-center gap-2 rounded-md px-1.5 py-1 hover:bg-surface-2"
          aria-label={`Account menu for ${user.full_name || user.username}`}
        >
          <span className="flex size-7 items-center justify-center rounded-full bg-surface-3 text-xs font-semibold">{initials}</span>
          <span className="hidden text-left leading-tight md:block">
            <span className="block text-sm font-medium">{user.full_name || user.username}</span>
            <span className="block text-xs text-subtle">{user.role === 'super_admin' ? 'Super admin' : user.designation || 'Staff'}</span>
          </span>
        </button>
      </Dropdown.Trigger>
      <Dropdown.Portal>
        <Dropdown.Content
          align="end"
          sideOffset={6}
          className="z-50 min-w-48 rounded-md border border-border bg-surface p-1 text-base shadow-pop"
        >
          <Dropdown.Item asChild>
            <NavLink to="/settings" className="flex h-8 items-center gap-2 rounded-sm px-2 outline-none data-[highlighted]:bg-surface-2">
              <Settings className="size-4 text-subtle" /> Settings
            </NavLink>
          </Dropdown.Item>
          <Dropdown.Separator className="my-1 h-px bg-border" />
          <Dropdown.Item
            onSelect={() => void logout()}
            className="flex h-8 cursor-pointer items-center gap-2 rounded-sm px-2 text-crit outline-none data-[highlighted]:bg-crit-soft"
          >
            <LogOut className="size-4" /> Log out
          </Dropdown.Item>
          {health.data?.version ? (
            <>
              <Dropdown.Separator className="my-1 h-px bg-border" />
              <Dropdown.Label className="px-2 py-1 text-xs text-subtle">Orbit {health.data.version}</Dropdown.Label>
            </>
          ) : null}
        </Dropdown.Content>
      </Dropdown.Portal>
    </Dropdown.Root>
  )
}

/** Green: changes on PCs show at once (the live stream is open). Grey: the pages refresh on their own timers. */
export function LiveDot() {
  const live = useLiveStatus() === 'live'
  const label = live ? 'Live: changes on PCs show at once' : 'Not live: pages refresh every 30 seconds'
  return (
    <Tooltip content={label}>
      <span role="status" tabIndex={0} aria-label={label} className="flex size-8 items-center justify-center rounded-md">
        <span className={cn('size-2 rounded-full', live ? 'bg-ok-dot' : 'bg-unknown-dot')} aria-hidden />
      </span>
    </Tooltip>
  )
}

export function AppShell() {
  // One live-update stream while a signed-in page is shown (lib/live.ts); polling stays as the fallback.
  useLiveUpdates()
  const { theme, toggle } = useTheme()
  const isMobile = useMedia('(max-width: 767px)')
  const isNarrow = useMedia('(max-width: 1279px)')
  // Sidebar: drag the right edge to resize; the button collapses it to icons. Both are remembered.
  const side = usePanel('sidebar', { defaultWidth: 232, min: 180, max: 360 })
  const [drawer, setDrawer] = useState(false)
  // The drawer closes itself when a nav link is clicked (Sidebar onNavigate), and on Esc.
  useEffect(() => {
    if (!drawer) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setDrawer(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [drawer])

  // Until the user picks, the sidebar collapses by itself on narrower screens.
  const collapsed = !isMobile && (side.collapsedChoice ?? isNarrow)
  const collapseLabel = collapsed ? 'Expand sidebar' : 'Collapse sidebar'

  return (
    <div className="relative flex h-full overflow-hidden">
      {!isMobile ? (
        <aside
          className="relative flex shrink-0 flex-col border-r border-border bg-surface"
          style={{ width: collapsed ? 56 : side.width }}
        >
          <div className={cn('flex h-[52px] items-center gap-2 border-b border-border pl-4 pr-2', collapsed && 'justify-center px-0')}>
            {collapsed ? (
              // Collapsed: the logo turns into the expand icon on hover.
              <Tooltip content={collapseLabel} side="right">
                <button
                  className="group flex size-8 items-center justify-center rounded-md hover:bg-surface-2"
                  aria-label={collapseLabel}
                  aria-expanded={false}
                  onClick={() => side.setCollapsed(false)}
                >
                  <OrbitMark className="size-6 shrink-0 group-hover:hidden group-focus-visible:hidden" />
                  <PanelLeftOpen className="hidden size-4 text-subtle group-hover:block group-focus-visible:block" />
                </button>
              </Tooltip>
            ) : (
              <>
                <OrbitMark className="size-6 shrink-0" />
                <span className="text-md font-semibold tracking-[-0.01em]">Orbit</span>
                <Tooltip content={collapseLabel} side="right">
                  <Button
                    variant="ghost"
                    size="icon"
                    className="ml-auto"
                    aria-label={collapseLabel}
                    aria-expanded
                    onClick={() => side.setCollapsed(true)}
                    icon={<PanelLeftClose />}
                  />
                </Tooltip>
              </>
            )}
          </div>
          <Sidebar collapsed={collapsed} />
          {!collapsed ? (
            <ResizeHandle
              width={side.width}
              min={side.min}
              max={side.max}
              onResize={side.setWidth}
              onReset={side.resetWidth}
              label="Resize sidebar"
            />
          ) : null}
        </aside>
      ) : null}

      {isMobile && drawer ? (
        <div className="fixed inset-0 z-40 flex">
          <div className="absolute inset-0 bg-overlay" onClick={() => setDrawer(false)} aria-hidden />
          <aside className="relative flex w-[260px] flex-col border-r border-border bg-surface" aria-label="Menu">
            <div className="flex h-[52px] items-center justify-between border-b border-border px-4">
              <span className="flex items-center gap-2">
                <OrbitMark className="size-6" />
                <span className="text-md font-semibold">Orbit</span>
              </span>
              <Button variant="ghost" size="icon" aria-label="Close menu" onClick={() => setDrawer(false)}>
                <X />
              </Button>
            </div>
            <Sidebar collapsed={false} onNavigate={() => setDrawer(false)} />
          </aside>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[52px] shrink-0 items-center justify-between gap-3 border-b border-border bg-surface px-4 md:px-6">
          <div className="flex items-center gap-2">
            {isMobile ? (
              <>
                <Button variant="ghost" size="icon" aria-label="Open menu" onClick={() => setDrawer(true)}>
                  <Menu />
                </Button>
                <OrbitMark className="size-6" />
              </>
            ) : null}
          </div>
          <div className="flex items-center gap-1">
            <LiveDot />
            <Tooltip content={theme === 'dark' ? 'Light theme' : 'Dark theme'}>
              <Button variant="ghost" size="icon" aria-label="Toggle theme" onClick={toggle}>
                {theme === 'dark' ? <Sun /> : <Moon />}
              </Button>
            </Tooltip>
            <UserMenu />
          </div>
        </header>
        {/* relative: hidden helper text (sr-only, position absolute) stays inside this scroll box; without it a long
            page made the whole window scroll and left an empty grey band under the app. */}
        <main className="relative min-h-0 flex-1 overflow-y-auto p-4 md:p-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
