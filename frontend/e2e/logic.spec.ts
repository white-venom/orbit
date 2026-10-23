// "What is behind this number?" checks (2026-09-25 UI audit):
// - "+N" lists open a full list by click and keyboard (not hover only), without opening the row behind them;
// - Overview numbers link to the matching filtered list;
// - an empty office (0 branches, 0 lines, 0 firewalls, 0 devices) shows what to do next, never "0 of 0" riddles;
// - a device with missing data says why instead of a bare dash;
// - internet lines can be added, edited and removed from the UI.
// Axe in light and dark, 375 px overflow, English only.
import { expect, test, type Page, type Route } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, setTheme, settle, watchPage } from './helpers'

interface Session {
  processes: { name: string }[]
}

async function json<T>(page: Page, path: string): Promise<T> {
  const res = await page.request.get(path)
  expect(res.ok(), path).toBeTruthy()
  return (await res.json()) as T
}

test.describe('what is behind a number', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('RDP "Running apps +N": click and keyboard open every app, the row is not opened', async ({ page }) => {
    const watch = watchPage(page)
    const sessions = (await json<{ items: Session[] }>(page, '/api/rdp/sessions')).items
    expect(sessions.some((x) => x.processes.length > 3), 'a live session with more than 3 apps').toBe(true)
    await page.goto('/rdp')
    await settle(page)

    const table = page.getByRole('table', { name: 'RDP sessions' })
    const more = table.getByRole('button', { name: /Show all \d+ apps/ }).filter({ hasText: /\+\d+/ }).first()
    // The accessible name carries the total ("chrome, Code, msedge +5. Show all 8 apps").
    const n = Number(/Show all (\d+)/.exec(await more.evaluate((el) => el.textContent ?? ''))![1])
    await expect(more).toContainText(`+${n - 3}`)

    // Mouse / touch: a click opens the full list; the row click (which opens the server) does not fire.
    await more.click()
    const pop = page.getByRole('dialog', { name: /^Apps of / })
    await expect(pop).toBeVisible()
    await expect(pop.getByRole('listitem')).toHaveCount(n)
    await expect(page).toHaveURL(/\/rdp/)
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await expectA11y(page, `apps popover (${theme})`)
    }
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    await screenshot(page, 'overflow-popover-rdp-1440-light')
    await page.keyboard.press('Escape')
    await expect(pop).toBeHidden()
    await expect(more).toBeFocused()

    // Keyboard: Enter opens, Esc closes.
    await page.keyboard.press('Enter')
    await expect(pop).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(pop).toBeHidden()
    await expect(page).toHaveURL(/\/rdp/)

    // Phone width: the list fits on screen.
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'rdp 375px with +N buttons')
    watch.expectClean()
  })

  test('device Users tab: "Top apps +N" opens every app with CPU and RAM', async ({ page }) => {
    const watch = watchPage(page)
    const servers = (await json<{ items: { id: number; online: string }[] }>(page, '/api/devices?type=rdp_server&limit=50')).items
    let target: { id: number; username: string; apps: number } | null = null
    for (const srv of servers.filter((x) => x.online === 'online')) {
      const d = await json<{ users: { username: string; top_apps: unknown[] }[] }>(page, `/api/devices/${srv.id}`)
      const u = d.users.find((x) => x.top_apps.length > 3)
      if (u) {
        target = { id: srv.id, username: u.username, apps: u.top_apps.length }
        break
      }
    }
    expect(target, 'a user with more than 3 top apps').not.toBeNull()
    await page.goto(`/devices/${target!.id}?tab=users`)
    await settle(page)
    const row = page.getByRole('table', { name: 'Logged-in users' }).locator('tbody tr', { hasText: target!.username }).first()
    await row.getByRole('button', { name: new RegExp(`Show all ${target!.apps} apps`) }).click()
    const pop = page.getByRole('dialog', { name: `Top apps of ${target!.username}` })
    await expect(pop.getByRole('listitem')).toHaveCount(target!.apps)
    await expect(pop.getByRole('listitem').first()).toContainText(/CPU .* · RAM /)
    await expectA11y(page, 'users tab apps popover')
    await page.keyboard.press('Escape')
    watch.expectClean()
  })

  test('risky port badge explains why and how to fix on click', async ({ page }) => {
    const watch = watchPage(page)
    const sec = await json<{ issues: { device_id: number; kind: string }[] }>(page, '/api/security')
    const withPort = sec.issues.find((i) => i.kind === 'risky_port')!
    await page.goto(`/devices/${withPort.device_id}`)
    await page.getByRole('tab', { name: /^Open ports/ }).click()
    await settle(page)
    await expect(page.getByText('Click a count to show only those, or a risk badge for why and how to fix it.')).toBeVisible()
    await page.getByRole('button', { name: /Why and how to fix/ }).first().click()
    const pop = page.getByRole('dialog', { name: /^Port \d+: / })
    await expect(pop.getByText('How to fix:')).toBeVisible()
    await expectA11y(page, 'risk popover')
    await page.keyboard.press('Escape')
    watch.expectClean()
  })

  test('overview numbers open the matching filtered list', async ({ page }) => {
    const watch = watchPage(page)
    const o = await json<{ systems: { offline: number }; rdp_servers: { sessions_idle: number } }>(page, '/api/overview')
    await page.goto('/')
    await settle(page)
    expect(o.systems.offline).toBeGreaterThan(0)
    await page.getByRole('link', { name: `${o.systems.offline} offline`, exact: true }).first().click()
    await expect(page).toHaveURL(/\/devices\?online=offline$/)
    await expect(page.getByRole('combobox', { name: 'Status' })).toHaveValue('offline')
    await settle(page)
    for (const t of await page.getByRole('table', { name: 'Devices' }).locator('tbody td:nth-child(2)').allInnerTexts()) expect(t).toContain('Offline')

    await page.goto('/')
    await settle(page)
    expect(o.rdp_servers.sessions_idle).toBeGreaterThan(0)
    // The demo moves sessions between active and idle, so the number can change between the API call and the page.
    await page.getByRole('link', { name: /^\d+ idle$/ }).first().click()
    await expect(page).toHaveURL(/\/rdp\?state=idle$/)
    await settle(page)
    await expect(page.getByRole('combobox', { name: 'Session state' })).toHaveValue('idle')
    // Retrying checks: the table may be re-rendering after a refresh (a one-time read once saw an empty cell).
    const states = page.getByRole('table', { name: 'RDP sessions' }).locator('tbody tr td:nth-child(3)')
    await expect(states.first()).toContainText('Idle')
    await expect(states.filter({ hasNotText: 'Idle' })).toHaveCount(0)

    // The device list "Users" number opens that device's Users tab.
    await page.goto('/devices?type=rdp_server')
    await settle(page)
    // The Users column is picked in "Columns" (not in the compact default set).
    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Users', exact: true }).click()
    await page.keyboard.press('Escape')
    const usersLink = page.getByRole('link', { name: /logged-in users? on / }).first()
    await usersLink.click()
    await expect(page).toHaveURL(/\/devices\/\d+\?tab=users$/)
    await expect(page.getByRole('tab', { name: /^Users/ })).toHaveAttribute('aria-selected', 'true')
    watch.expectClean()
  })

  test('internet lines: add, edit and remove from the page', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/lines')
    await settle(page)
    await page.getByRole('button', { name: 'Add internet line' }).click()
    const add = page.getByRole('dialog', { name: 'Add internet line' })
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(add.getByText('Name is required')).toBeVisible()
    await add.getByLabel('Name').fill('E2E broadband')
    await add.getByLabel('Type').selectOption('broadband')
    await add.getByLabel('Internet provider (ISP)').fill('Test ISP')
    await add.getByLabel('Static IPs').fill('203.0.113.50, 203.0.113')
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(add.getByText('Not an IP address: 203.0.113')).toBeVisible()
    await add.getByLabel('Static IPs').fill('203.0.113.50\n203.0.113.51')
    await expectA11y(page, 'add line dialog')
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'E2E broadband added' })).toBeVisible()
    await expect(add).toBeHidden()

    // The new line is selected and shows its settings.
    await expect(page.getByRole('heading', { level: 2, name: 'E2E broadband' })).toBeVisible()
    await expect(page.getByText('203.0.113.51')).toBeVisible()
    await page.getByRole('button', { name: 'Edit E2E broadband' }).click()
    const edit = page.getByRole('dialog', { name: 'Edit E2E broadband' })
    await edit.getByLabel('Speed (Mbps)').fill('200')
    await edit.getByRole('button', { name: 'Save changes' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'E2E broadband saved' })).toBeVisible()
    await expect(page.locator('button[aria-pressed="true"]')).toContainText('200 Mbps')

    // Remove asks first and names the line.
    await page.getByRole('button', { name: 'Remove E2E broadband' }).click()
    const confirm = page.getByRole('dialog', { name: 'Remove E2E broadband?' })
    await expect(confirm).toContainText('Nothing is changed on the line or the firewall.')
    await confirm.getByRole('button', { name: 'Remove line' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'E2E broadband removed' })).toBeVisible()
    await expect(page.getByRole('heading', { level: 2, name: 'E2E broadband' })).toHaveCount(0)
    watch.expectClean()
  })

  // Runs after the lines test, which leaves audit entries with details.
  test('audit log: plain-English actions, "login" finds sign-ins, details on click', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/admin/audit')
    await settle(page)
    await page.getByLabel('Filter by action').fill('login')
    await settle(page)
    const table = page.getByRole('table', { name: 'Audit log' })
    await expect(table.getByText('Signed in', { exact: true }).first()).toBeVisible()
    await page.getByLabel('Filter by action').fill('line.create')
    await settle(page)
    await expect(table.getByText('Added an internet line', { exact: true }).first()).toBeVisible()
    await table.getByRole('button', { name: /^\d+ details?$/ }).first().click()
    const pop = page.getByRole('dialog', { name: /^Added an internet line · / })
    await expect(pop.getByRole('listitem').filter({ hasText: 'E2E broadband' })).toBeVisible()
    await expectA11y(page, 'audit details popover')
    await page.keyboard.press('Escape')
    await expectEnglishOnly(page, 'audit')
    watch.expectClean()
  })
})

// ---- An office with nothing set up yet (the first day on real data) ---------------------------------

const AS_OF = new Date().toISOString()
const EMPTY: Record<string, unknown> = {
  '/overview': {
    as_of: AS_OF,
    systems: { total: 0, online: 0, offline: 0 },
    rdp_servers: { total: 0, online: 0, offline: 0, sessions_active: 0, sessions_idle: 0, sessions_disconnected: 0 },
    internet: { internet_ok: 0, lan_only: 0, offline: 0, unknown: 0 },
    lines: { total: 0, up: 0, degraded: 0, down: 0 },
    firewalls: { total: 0, ok: 0, warning: 0, critical: 0, unknown: 0 },
    pending_devices: 0,
    unknown_devices: 0,
    branches: [],
    recent_events: [],
  },
  '/tree': [],
  '/devices': { items: [], total: 0, as_of: AS_OF },
  '/devices/pending': { items: [], total: 0, as_of: AS_OF },
  '/lines': { items: [], as_of: AS_OF },
  '/firewalls': { items: [], as_of: AS_OF },
  '/networks': { items: [] },
  '/rdp/servers': { items: [], as_of: AS_OF },
  '/rdp/sessions': { items: [], total: 0, as_of: AS_OF },
  '/rdp/history': { items: [], total: 0 },
  '/logons': { items: [], total: 0 },
  '/security': {
    as_of: AS_OF,
    totals: { devices: 0, with_issues: 0, critical: 0, warning: 0 },
    antivirus: { ok: 0, off: 0, outdated: 0, unknown: 0 },
    updates: { up_to_date: 0, pending: 0, unknown: 0 },
    risky_ports: [],
    issues: [],
  },
}

/** A PC that is approved but has sent almost nothing yet (just installed). */
const FRESH_PC = {
  id: 99999,
  hostname: 'NEW-PC-01',
  serial: null,
  type: 'pc',
  state: 'approved',
  online: 'online',
  internet: 'unknown',
  health: 'unknown',
  branch_id: null,
  room_id: null,
  branch_name: null,
  room_name: null,
  primary_ip: '192.168.5.140',
  os_name: null,
  logged_in_user: null,
  uptime_seconds: null,
  last_seen_at: AS_OF,
  last_input_at: null,
  rx_bps: null,
  tx_bps: null,
  sessions_count: null,
  users_count: null,
  discovered_by: 'agent',
  hardware: { manufacturer: null, model: null, cpu: null, cpu_cores: null, ram_gb: null, disks: [], bios_serial: null },
  os: { name: null, version: null, build: null, install_date: null, last_boot_at: null },
  ips: [],
  open_ports: [],
  software: [],
  security: { antivirus: null, windows_update: null },
  risky_ports: [],
  security_issues: [],
  sessions: [],
  session_history: [],
  users: [],
  users_totals: null,
  last_logons: [],
  remote: { mesh_node_id: null, rdp_address: null },
  zabbix_host_id: null,
  agent_version: null,
  notes: null,
}

async function emptyOffice(page: Page) {
  await page.route('**/api/**', (route: Route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname.replace(/^\/api/, '')
    if (req.method() !== 'GET') return route.continue()
    if (path === `/devices/${FRESH_PC.id}`) return route.fulfill({ json: FRESH_PC })
    if (path.startsWith(`/devices/${FRESH_PC.id}/metrics`)) return route.fulfill({ json: { metric: 'cpu', unit: '%', points: [] } })
    // Placement chip: a PC that was never checked (the chip stays hidden).
    if (path === `/devices/${FRESH_PC.id}/placement/chip`)
      return route.fulfill({ json: { device_id: FRESH_PC.id, status: 'unknown', snoozed: false, headline: '', last_checked_at: null } })
    // The outside door card: switched off (the default since 23 Oct 2026), so the device page shows no card.
    if (path === `/devices/${FRESH_PC.id}/door`)
      return route.fulfill({
        json: {
          enabled: false, state: 'none', blocked: false, blocked_at: null, blocked_by: null, blocked_reason: null, last_used_at: null,
          last_ip: null, tunnels_open: 0, certificates: [], can_revoke: false, can_allow: false,
        },
      })
    // Request 147's uninstall card: nothing removed, no code waiting, approval needed (the default).
    if (path === `/devices/${FRESH_PC.id}/uninstall`) return route.fulfill({ json: { open: false, code: null, removed: null } })
    // Phase 2 panels of the device page, as the server answers for a PC that has reported nothing yet.
    // Access history of a PC that has only just asked to join (nothing recorded yet in this made-up office).
    if (path === `/devices/${FRESH_PC.id}/access-history`) return route.fulfill({ json: { items: [], total: 0 } })
    if (path === `/devices/${FRESH_PC.id}/disk-health`)
      return route.fulfill({ json: { device_id: FRESH_PC.id, state: 'unknown', has_data: false, needs_agent: true, disks: [] } })
    if (path === `/devices/${FRESH_PC.id}/power`)
      return route.fulfill({
        json: {
          device_id: FRESH_PC.id,
          hostname: FRESH_PC.hostname,
          power_protect: false,
          warn_minutes: 5,
          market_hours_guard: true,
          linked: false,
          online: null,
          users: null,
          remote_users: 0,
          refusals: { restart: null, shutdown: null, sleep: null },
          skips: { restart: null, shutdown: null, sleep: null, wake: null, cancel: null },
          can_force: true,
          as_of: AS_OF,
        },
      })
    const body = EMPTY[path]
    return body !== undefined ? route.fulfill({ json: body }) : route.continue()
  })
}

test.describe('empty office', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
    await emptyOffice(page)
  })

  test('every page says what to do next, no "0 of 0" riddles', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    await expect(page.getByText('No branches yet')).toBeVisible()
    await expect(page.getByRole('link', { name: 'Add branches and rooms in Locations' })).toBeVisible()
    await expect(page.getByText('No internet lines added yet')).toBeVisible()
    await expect(page.getByText('No firewalls added yet')).toBeVisible()
    await expect(page.getByText('No RDP servers or shared PCs yet')).toBeVisible()
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `empty overview (${theme})`)
    }
    await setTheme(page, 'light')
    await screenshot(page, 'empty-overview-1440-light')

    await page.goto('/devices')
    await settle(page)
    await expect(page.getByText('No devices yet')).toBeVisible()
    await expect(page.getByRole('link', { name: 'Pending', exact: true }).last()).toBeVisible()

    await page.goto('/rdp')
    await settle(page)
    await expect(page.getByText(/^No RDP servers or shared PCs yet\./).first()).toBeVisible()

    await page.goto('/security')
    await settle(page)
    await expect(page.getByText('No PCs or servers have reported yet')).toBeVisible()

    await page.goto('/lines')
    await settle(page)
    await expect(page.getByText('No internet lines added yet')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Add internet line' }).first()).toBeVisible()
    await expect(page.getByText('No trading lines added yet')).toBeVisible()

    await page.goto('/firewalls')
    await settle(page)
    await expect(page.getByText('No firewalls added yet')).toBeVisible()

    await page.goto('/admin/locations')
    await settle(page)
    await expect(page.getByRole('button', { name: 'Add the first branch' })).toBeVisible()

    await page.setViewportSize({ width: 375, height: 812 })
    for (const path of ['/', '/lines', '/admin/locations']) {
      await page.goto(path)
      await settle(page)
      await expectNoOverflow(page, `empty ${path} 375px`)
    }
    await expectEnglishOnly(page, 'empty office')
    watch.expectClean()
  })

  test('a just-installed PC says why values are missing, and hides unknown tab counts', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto(`/devices/${FRESH_PC.id}`)
    await expect(page.getByRole('heading', { level: 1, name: FRESH_PC.hostname })).toBeVisible()
    await settle(page)
    // Tab labels carry no "—" and no misleading 0 before the first report.
    await expect(page.getByRole('tab', { name: 'Users', exact: true })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Software', exact: true })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Open ports', exact: true })).toBeVisible()
    await expect(page.getByText('Not reported yet').first()).toBeVisible()
    await expect(page.getByText('No keyboard or mouse use reported yet')).toBeVisible()
    await expect(page.getByText(/Not checked yet: the agent sends antivirus and update status/)).toBeVisible()
    await expect(page.getByText('No issues found')).toHaveCount(0)
    await page.getByRole('tab', { name: 'Software', exact: true }).click()
    await expect(page.getByText('No software list yet')).toBeVisible()
    await expect(page.getByText(/sends the list of installed software every 5 minutes/)).toBeVisible()
    await page.getByRole('tab', { name: 'Users', exact: true }).click()
    await expect(page.getByText('No user data yet')).toBeVisible()
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await expect(page.getByRole('heading', { level: 1, name: FRESH_PC.hostname })).toBeVisible()
      await settle(page)
      await expectA11y(page, `fresh pc (${theme})`)
    }
    watch.expectClean()
  })
})
