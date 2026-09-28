// Logged-in users and their resources (agent item orbit.users): the Users tab of a device, the per-user
// CPU/RAM bars on the RDP page and the Users column of the device list.
// Checks axe in light and dark, overflow at 1440 and 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, setTheme, settle, watchPage } from './helpers'

interface User {
  session_id: number
  username: string
  state: 'active' | 'idle' | 'disconnected'
  cpu_pct: number | null
  client_device_id: number | null
  top_apps: { name: string }[]
}
interface Detail {
  id: number
  hostname: string
  type: string
  online: string
  discovered_by: string
  users: User[]
  users_totals: { cpu_count: number; mem_total_mb: number; gpu_available: boolean } | null
}
interface Summary {
  id: number
  hostname: string
  type?: string
  online: string
  users_count: number | null
  discovered_by: string
  user_loads?: { username: string }[]
}

async function detail(page: Page, id: number): Promise<Detail> {
  const res = await page.request.get(`/api/devices/${id}`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Detail
}

async function list(page: Page, path: string): Promise<Summary[]> {
  const res = await page.request.get(path)
  expect(res.ok()).toBeTruthy()
  return ((await res.json()) as { items: Summary[] }).items
}

async function openUsersTab(page: Page) {
  await page.getByRole('tab', { name: /^Users/ }).click()
  await settle(page)
}

test.describe('logged-in users', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('RDP page: per-user CPU and RAM bars, tile opens the Users tab', async ({ page }) => {
    const watch = watchPage(page)
    // Rack RDP servers (the page lists every RDP host; the demo shared PC has two sessions of one user name).
    const servers = (await list(page, '/api/rdp/servers')).filter(
      (s) => s.type === 'rdp_server' && s.online === 'online' && (s.user_loads?.length ?? 0) > 0,
    )
    expect(servers.length).toBeGreaterThan(0)
    await page.goto('/rdp')
    await settle(page)

    // Bars carry a text summary (never colour alone), and a legend on hover.
    await expect(page.getByRole('img', { name: /^CPU \d+%: / }).first()).toBeVisible()
    await expect(page.getByRole('img', { name: /^RAM \d+%: / }).first()).toBeVisible()
    const s = servers[0]
    const tile = page.getByRole('link', { name: new RegExp(`^.*${s.hostname}`) }).first()
    await tile.getByText(/^Top: /).hover()
    const legend = page.getByRole('tooltip').filter({ hasText: `Load by user on ${s.hostname}` })
    await expect(legend).toBeVisible()
    await expect(legend.getByText('System and services', { exact: true })).toBeVisible()
    await expect(legend.getByText(s.user_loads![0].username, { exact: true })).toBeVisible()
    await page.mouse.move(0, 0)

    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `rdp page bars (${theme})`)
      await expectNoOverflow(page, `rdp page ${theme} 1440px`)
    }
    await screenshot(page, 'rdp-user-bars-1440-dark')
    await setTheme(page, 'light')
    await settle(page)
    await screenshot(page, 'rdp-user-bars-1440-light')
    await expectEnglishOnly(page, 'rdp page bars')

    // Clicking a tile opens that server with the Users tab selected.
    await page.getByRole('link', { name: new RegExp(`^.*${s.hostname}`) }).first().click()
    await expect(page).toHaveURL(new RegExp(`/devices/${s.id}\\?tab=users$`))
    await expect(page.getByRole('heading', { level: 1, name: s.hostname })).toBeVisible()
    await expect(page.getByRole('tab', { name: /^Users/ })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('table', { name: 'Logged-in users' })).toBeVisible()
    watch.expectClean()
  })

  test('RDP server Users tab: busiest first, hints, both themes, 1440 and 375 px', async ({ page }) => {
    const watch = watchPage(page)
    const servers = (await list(page, '/api/devices?type=rdp_server&limit=50')).filter((s) => s.online === 'online')
    let d: Detail | null = null
    for (const s of servers) {
      const x = await detail(page, s.id)
      if (x.users.length >= 2) {
        d = x
        break
      }
    }
    expect(d, 'an online RDP server with 2+ users').not.toBeNull()
    const server = d!
    await page.goto(`/devices/${server.id}`)
    await expect(page.getByRole('heading', { level: 1, name: server.hostname })).toBeVisible()
    await expect(page.getByRole('tab', { name: new RegExp(`^Users ${server.users.length}$`) })).toBeVisible()
    await openUsersTab(page)

    const table = page.getByRole('table', { name: 'Logged-in users' })
    await expect(table.locator('tbody tr')).toHaveCount(server.users.length)
    // Sorted by CPU, busiest first.
    await expect(table.locator('tbody tr').first()).toContainText(server.users[0].username)
    await expect(table.getByRole('columnheader', { name: /CPU/ })).toHaveAttribute('aria-sort', 'descending')
    // Session state is a text label; the network column is labelled as a proxy.
    await expect(table.getByText(/^(Active|Idle|Disconnected)$/).first()).toBeVisible()
    await table.getByText('Connections', { exact: true }).hover()
    await expect(page.getByRole('tooltip').filter({ hasText: 'not a speed' })).toBeVisible()
    await page.mouse.move(0, 0)
    await expect(page.getByText(/Windows can.t measure network use per user/).first()).toBeVisible()
    // Remote users link to their branch PC.
    const withClient = server.users.find((u) => u.client_device_id)
    if (withClient) await expect(table.locator(`a[href="/devices/${withClient.client_device_id}"]`).first()).toBeVisible()

    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await openUsersTab(page)
      await expectA11y(page, `users tab rdp server (${theme}, 1440px)`)
      await expectNoOverflow(page, `users tab rdp server ${theme} 1440px`)
      await screenshot(page, `device-users-rdp-1440-${theme}`)
    }
    await expectEnglishOnly(page, 'users tab rdp server')

    await page.setViewportSize({ width: 375, height: 812 })
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await openUsersTab(page)
      await expectA11y(page, `users tab rdp server (${theme}, 375px)`)
      await expectNoOverflow(page, `users tab rdp server ${theme} 375px`)
      if (theme === 'light') await screenshot(page, 'device-users-rdp-375-light')
    }
    watch.expectClean()
  })

  test('PC Users tab and empty state; no tab for agentless PCs', async ({ page }) => {
    const watch = watchPage(page)
    const pcs = (await list(page, '/api/devices?type=pc&limit=500')).filter((p) => p.online === 'online')
    const one = pcs.find((p) => p.users_count === 1)!
    const d = await detail(page, one.id)
    await page.goto(`/devices/${one.id}?tab=users`)
    await expect(page.getByRole('heading', { level: 1, name: one.hostname })).toBeVisible()
    await expect(page.getByRole('tab', { name: /^Users 1$/ })).toHaveAttribute('aria-selected', 'true')
    await settle(page)
    const table = page.getByRole('table', { name: 'Logged-in users' })
    await expect(table.locator('tbody tr')).toHaveCount(1)
    await expect(table.getByText(d.users[0].username, { exact: true })).toBeVisible()
    if (d.users_totals?.gpu_available) await expect(table.getByRole('columnheader', { name: 'GPU' })).toBeVisible()
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `users tab pc (${theme})`)
    }
    await screenshot(page, 'device-users-pc-1440-light')

    const nobody = pcs.find((p) => p.users_count === 0)
    if (nobody) {
      await page.goto(`/devices/${nobody.id}?tab=users`)
      await expect(page.getByRole('heading', { level: 1, name: nobody.hostname })).toBeVisible()
      await expect(page.getByText('No one is logged in', { exact: true })).toBeVisible()
      await expectA11y(page, 'users tab empty state')
    }

    const clients = await list(page, '/api/devices?type=rdp_client&limit=500')
    const agentless = clients.find((c) => c.discovered_by === 'rdp')!
    await page.goto(`/devices/${agentless.id}?tab=users`)
    await expect(page.getByRole('heading', { level: 1, name: agentless.hostname })).toBeVisible()
    await expect(page.getByRole('tab', { name: /^Users/ })).toHaveCount(0)
    await expect(page.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true')
    watch.expectClean()
  })

  test('device list: Users column (picked in Columns) sorts; no sideways page scroll at 375 px', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices?type=rdp_server')
    await settle(page)
    const header = page.getByRole('columnheader', { name: 'Users', exact: true })
    await expect(header).toHaveCount(0) // not in the compact default set
    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Users', exact: true }).click()
    await page.keyboard.press('Escape')
    await expect(header).toBeVisible()
    await header.getByRole('button').click()
    await header.getByRole('button').click()
    await expect(header).toHaveAttribute('aria-sort', 'descending')
    await expectA11y(page, 'device list users column')
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    // A picked column shows at every width: the table scrolls inside its card, the page does not.
    await expectNoOverflow(page, 'device list 375px')
    watch.expectClean()
  })
})
