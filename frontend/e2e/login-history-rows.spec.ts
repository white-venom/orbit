// Login history rows from the live audit of 28 Sep 2026: two RDP reconnects 17 s apart are one row, a logon and
// logoff in the same second is a quiet "Password check", and a failed console-type logon inside a Remote Desktop
// session is a "Wrong password" that names the session's PC. The API is mocked with those real rows so the page is
// checked the way the office sees it: text, tooltips, links, axe in light and dark, English only, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

const SERVER = 'WIN-OBU4J742GQC'
const TRADER = 'DESKTOP-1SN61KF'

function rows(serverId: number, traderId: number) {
  const base = {
    domain: null,
    source_device_id: null,
    reconnect: false,
    repeat_count: 1,
    first_at: null,
    password_check: false,
    in_rdp_session: null,
    branch_name: 'Head Office',
    room_name: 'IT Room',
  }
  const onServer = { ...base, device_id: serverId, hostname: SERVER }
  const onTrader = { ...base, device_id: traderId, hostname: TRADER }
  return [
    {
      ...onServer,
      id: 48,
      at: '2026-09-28T13:09:49Z',
      event: 'failed',
      username: 'SUJEET',
      logon_type: 2,
      logon_type_label: 'Password prompt',
      source_ip: null,
      source_host: null,
      in_rdp_session: { client_name: TRADER, client_ip: '192.168.5.68', client_device_id: traderId },
    },
    {
      ...onServer,
      id: 42,
      at: '2026-09-28T10:41:53Z',
      event: 'logon',
      username: 'SUJEET',
      logon_type: 10,
      logon_type_label: 'Remote Desktop',
      source_ip: '192.168.5.68',
      source_host: TRADER,
      source_device_id: traderId,
      reconnect: true,
      repeat_count: 2,
      first_at: '2026-09-28T10:41:36Z',
    },
    {
      ...onTrader,
      id: 39,
      at: '2026-09-28T07:01:52Z',
      event: 'failed',
      username: 'BSM',
      logon_type: 2,
      logon_type_label: 'Console',
      source_ip: null,
      source_host: null,
    },
    {
      ...onTrader,
      id: 36,
      at: '2026-09-28T04:55:41Z',
      event: 'logon',
      username: 'BSM',
      logon_type: 2,
      logon_type_label: 'Console',
      source_ip: null,
      source_host: null,
      password_check: true,
    },
    {
      ...onTrader,
      id: 35,
      at: '2026-09-28T04:55:01Z',
      event: 'logon',
      username: 'BSM',
      logon_type: 2,
      logon_type_label: 'Console',
      source_ip: null,
      source_host: null,
    },
  ]
}

async function ids(page: Page): Promise<[number, number]> {
  const body = (await (await page.request.get('/api/devices?limit=2')).json()) as { items: { id: number }[] }
  return [body.items[0].id, body.items[1].id]
}

test.describe('Login history rows', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('reconnect runs, password checks and wrong passwords in a session read right', async ({ page }) => {
    const watch = watchPage(page)
    const [serverId, traderId] = await ids(page)
    const items = rows(serverId, traderId)
    await page.route('**/api/logons?*', (route) => route.fulfill({ json: { items, total: items.length } }))
    await page.goto('/logins')
    await settle(page)
    const table = page.getByRole('table', { name: 'Login history' })
    const row = (id: number) => table.locator('tbody tr').nth(items.findIndex((r) => r.id === id))
    const closeTooltips = async () => {
      await page.keyboard.press('Escape')
      await page.mouse.move(0, 0)
      await expect(page.getByRole('tooltip')).toHaveCount(0)
    }
    const tooltipOf = async (id: number, badge: string, text: string) => {
      await closeTooltips()
      await row(id).getByText(badge, { exact: true }).hover()
      await expect(page.getByRole('tooltip').filter({ hasText: text })).toBeVisible()
    }

    // a. Two reconnects 17 s apart: one row.
    await expect(row(42)).toContainText('Reconnected · 2 times')
    await tooltipOf(42, 'Reconnected · 2 times', '2 times within 17 s')

    // b. A password prompt on the trader PC: a quiet row, at the machine, not a sign-in.
    await expect(row(36)).toContainText('Password check')
    await expect(row(36)).toContainText('At the machine')
    await expect(row(35)).toContainText('Logged on')
    await tooltipOf(36, 'Password check', 'nobody signed in')
    await tooltipOf(48, 'Wrong password', 'lock screen')
    await closeTooltips()

    // c. A wrong password inside SUJEET's RDP session: the session's PC, not "Console".
    await expect(row(48)).toContainText('Wrong password')
    await expect(row(48)).toContainText('In RDP session from')
    await expect(row(48).getByRole('link', { name: TRADER })).toHaveAttribute('href', `/devices/${traderId}`)
    await expect(row(48)).toContainText('192.168.5.68')
    await expect(row(48)).not.toContainText('Console')
    // A real failed logon at the trader PC keeps "At the machine".
    await expect(row(39)).toContainText('Failed logon')
    await expect(row(39)).toContainText('At the machine')

    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await page.waitForTimeout(300)
      await expectA11y(page, `login history rows (${theme})`)
    }
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    await expectEnglishOnly(page, 'login history rows')
    await page.setViewportSize({ width: 375, height: 800 })
    await page.waitForTimeout(300)
    await expectNoOverflow(page, 'login history rows at 375 px')
    await expect(row(48)).toContainText('Wrong password') // the badge stays when the Source column is hidden
    watch.expectClean()
  })
})
