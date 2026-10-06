// Data used per PC: the Devices "Data today" column (Columns chooser, sort, ?sort=data_today preset), the device
// page's Network tab (data used per network card, daily chart + table, Sites from the firewall logs, the empty
// state without firewall logs, "Since <day>" on a new PC), the Overview's "Top data users today" and the Internet
// usage page.
// Checks axe in light and dark, English only, and no sideways page scroll at 375 px.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

async function a11yBothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function phone(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 800 })
  await page.waitForTimeout(300)
  await expectNoOverflow(page, `${label} at 375 px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get(`/api/devices?q=${hostname}`)
  const body = (await res.json()) as { items: { id: number; hostname: string }[] }
  const d = body.items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

// A "↓ 1.2 GB ↑ 80 MB" cell as text: the arrows are hidden from screen readers, which hear "Download … upload …".
const DOWN_UP = /Download\s+[\d.]+ (B|kB|MB|GB|TB)[\s\S]*upload\s+[\d.]+ (B|kB|MB|GB|TB)/

/** Download + upload bytes of a rendered "↓ … ↑ …" cell (for order checks). */
function totalOf(text: string): number {
  const mult = { B: 1, kB: 1e3, MB: 1e6, GB: 1e9, TB: 1e12 } as const
  const part = (re: RegExp) => {
    const m = re.exec(text)
    return m ? Number(m[1]) * mult[m[2] as keyof typeof mult] : 0
  }
  if (!DOWN_UP.test(text)) return -1
  return part(/Download\s+([\d.]+) (B|kB|MB|GB|TB)/) + part(/upload\s+([\d.]+) (B|kB|MB|GB|TB)/)
}

test.describe('Data used', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('Devices: Data today column from the chooser, biggest first on the first click, and the ?sort preset', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    await settle(page)
    const table = page.getByRole('table', { name: 'Devices' })
    await expect(table.locator('thead th').filter({ hasText: 'Data today' })).toHaveCount(0) // not in the default set

    await page.getByRole('button', { name: /^Columns: / }).click()
    await page.getByRole('menu').getByRole('menuitemcheckbox', { name: 'Data today', exact: true }).click()
    await page.keyboard.press('Escape')
    const header = table.locator('thead th').filter({ hasText: 'Data today' })
    await expect(header).toHaveClass(/text-right/)
    await header.getByRole('button').click()
    await expect(header).toHaveAttribute('aria-sort', 'descending')
    const cells = table.locator('tbody tr td:nth-child(' + ((await table.locator('thead th').allInnerTexts()).findIndex((t) => t.includes('Data today')) + 1) + ')')
    const first = await cells.nth(0).innerText()
    const second = await cells.nth(1).innerText()
    expect(first).toMatch(/↓/)
    expect(first).toMatch(DOWN_UP)
    expect(totalOf(first)).toBeGreaterThanOrEqual(totalOf(second))
    // Put the columns back for the other specs (the choice is stored per browser).
    await page.getByRole('button', { name: /^Columns: / }).click()
    await page.getByRole('menu').getByRole('menuitem', { name: 'Reset to default' }).click()
    await page.keyboard.press('Escape')

    // The Overview link: ?sort=data_today shows the column sorted biggest first, with a chip to clear it.
    await page.goto('/devices?sort=data_today')
    await settle(page)
    await expect(page.getByRole('button', { name: /Most data used today/ })).toBeVisible()
    await expect(page.getByText(/not only internet/)).toBeVisible()
    const top = (await (await page.request.get('/api/devices?sort=data_today&limit=1')).json()) as { items: { hostname: string }[] }
    await expect(table.locator('tbody tr').first()).toContainText(top.items[0].hostname)
    await a11yBothThemes(page, 'devices sorted by data')
    await expectEnglishOnly(page, 'devices sorted by data')
    await page.getByRole('button', { name: /Most data used today/ }).click()
    await expect(page).not.toHaveURL(/sort=/)
    await expect(table.locator('thead th').filter({ hasText: 'Data today' })).toHaveCount(0)
    watch.expectClean()
  })

  test('Device page: data used per network card, daily chart and table, sites from the firewall', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-SPC01') // office LAN + trading LAN
    await page.goto(`/devices/${id}?tab=network`)
    await settle(page)
    await expect(page.getByRole('tab', { name: /Network/ })).toHaveAttribute('aria-selected', 'true')

    const used = page.locator('div.rounded-lg').filter({ has: page.getByRole('heading', { name: 'Data used' }) })
    await expect(used.getByText('Today', { exact: true }).first()).toBeVisible()
    await expect(used.getByText('30 days', { exact: true }).first()).toBeVisible()
    const split = used.locator('p', { hasText: '30 days by network:' })
    // "Trading: 144 GB · Office: 55 GB": name and amount kept apart (purpose-split.tsx).
    await expect(split).toContainText(/Trading: [\d.]+ GB/)
    await expect(split).toContainText(/Office: [\d.]+ (MB|GB)/)
    await expect(split).toContainText('trading networks carry market data, not internet')
    await expect(used.getByRole('img', { name: /Data used per day over 30 days/ })).toBeVisible()
    await expect(used.getByRole('table', { name: 'Data used per network card' }).locator('tbody tr')).toHaveCount(2)
    await expect(used.getByRole('table', { name: 'Data used per network card' })).toContainText('Trading LAN')

    // The honest label, reachable by keyboard / touch.
    await used.getByRole('button', { name: 'About: What is counted' }).click()
    await expect(page.getByRole('dialog', { name: 'What is counted' })).toContainText(/Exact internet use per website comes from the firewall/)
    await page.keyboard.press('Escape')

    // The chart's numbers as a table, and the 7-day range.
    await used.getByText('Daily numbers').click()
    await expect(used.getByRole('table', { name: 'Data used per day' }).locator('tbody tr')).toHaveCount(30)
    await used.getByRole('radio', { name: '7 days' }).click()
    await expect(used.getByRole('table', { name: 'Data used per day' }).locator('tbody tr')).toHaveCount(7)

    const sites = page.locator('div.rounded-lg').filter({ has: page.getByRole('heading', { name: 'Sites', exact: true }) })
    const siteRows = sites.getByRole('table', { name: /Sites used by/ }).locator('tbody tr')
    await expect(siteRows.first()).toBeVisible()
    await expect(sites).toContainText('%')
    await sites.getByRole('radio', { name: '30 days' }).click()
    await expect(sites.getByRole('radio', { name: '30 days' })).toHaveAttribute('aria-checked', 'true')
    await settle(page)

    await a11yBothThemes(page, 'device network tab')
    await expectEnglishOnly(page, 'device network tab')
    await screenshot(page, 'data-usage-device')
    await phone(page, 'device network tab')
    watch.expectClean()
  })

  test('Device page: explicit states without firewall logs and without the agent', async ({ page }) => {
    const watch = watchPage(page)
    await page.route('**/api/devices/*/sites*', async (route) => {
      const url = new URL(route.request().url())
      const id = Number(url.pathname.split('/')[3])
      await route.fulfill({
        json: {
          device_id: id,
          range: 'today',
          source: 'none',
          as_of: new Date().toISOString(),
          last_log_at: null,
          total: { rx_bytes: 0, tx_bytes: 0, sessions: 0 },
          items: [],
          more: 0,
        },
      })
    })
    const pc = await deviceId(page, 'HO-R1-PC01')
    await page.goto(`/devices/${pc}?tab=network`)
    await settle(page)
    await expect(page.getByText('No firewall traffic logs yet')).toBeVisible()
    await expect(page.getByText(/turn on traffic logging/)).toBeVisible()
    await expect(page.getByText(/setup guide 04/).first()).toBeVisible() // plain words, no file path (QA 2026-10-04)

    // An RDP-connected PC without the agent: no counters, and it says why.
    const devices = (await (await page.request.get('/api/devices?limit=500')).json()) as { items: { id: number; discovered_by: string }[] }
    const agentless = devices.items.find((d) => d.discovered_by === 'rdp')!
    await page.goto(`/devices/${agentless.id}?tab=network`)
    await settle(page)
    await expect(page.getByText('No data used yet')).toBeVisible()
    await expect(page.getByText(/counted by the Orbit agent, which is not installed/)).toBeVisible()
    await a11yBothThemes(page, 'device network tab, empty states')
    await expectEnglishOnly(page, 'device network tab, empty states')
    watch.expectClean()
  })

  test('Device page: a new PC says "since <day>" instead of a full 7 / 30 days', async ({ page }) => {
    const watch = watchPage(page)
    // Like DESKTOP-1SN61KF on the live office: approved today, so all three totals are the same bytes.
    const istDay = (ms: number) => new Date(ms + 5.5 * 3600_000).toISOString().slice(0, 10)
    const today = istDay(Date.now())
    const days = Array.from({ length: 30 }, (_, i) => istDay(Date.now() - (29 - i) * 86_400_000))
    const t = { rx_bytes: 850_000_000, tx_bytes: 42_000_000 }
    await page.route('**/api/devices/*/data-usage*', async (route) => {
      const url = new URL(route.request().url())
      const range = url.searchParams.get('range') ?? '30d'
      const shown = range === '7d' ? days.slice(-7) : days
      await route.fulfill({
        json: {
          device_id: Number(url.pathname.split('/')[3]),
          range,
          source: 'agent',
          as_of: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          first_day: today,
          today: t,
          last_7d: t,
          last_30d: t,
          days: shown.map((day) => (day === today ? { day, ...t } : { day, rx_bytes: null, tx_bytes: null })),
          cards: [{ interface: 'Ethernet', ip: '192.168.5.68', cidr: null, network_name: null, purpose: null, today: t, total: t }],
          purposes: [{ purpose: null, ...t }],
        },
      })
    })
    const id = await deviceId(page, 'HO-R1-PC01')
    await page.goto(`/devices/${id}?tab=network`)
    await settle(page)
    const used = page.locator('div.rounded-lg').filter({ has: page.getByRole('heading', { name: 'Data used' }) })
    const month = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][Number(today.slice(5, 7)) - 1]
    const since = `Since ${today.slice(8, 10)} ${month}`
    const figures = used.locator('div.grid').first()
    // Under 7 days of data the 7 and 30 day totals are the same number: one "Since …" figure, not two (QA 2026-10-04).
    await expect(figures.getByText(since, { exact: true })).toHaveCount(1)
    await expect(figures.getByText('Today', { exact: true })).toBeVisible()
    await expect(used.getByText(/so the 7 and 30 day totals cover only those days\./)).toBeVisible()
    await expect(used.locator('p', { hasText: `${since} by network:` })).toBeVisible()
    await expect(used.getByRole('table', { name: 'Data used per network card' }).locator('thead')).toContainText(since)
    await a11yBothThemes(page, 'device network tab, new PC')
    await expectEnglishOnly(page, 'device network tab, new PC')
    await phone(page, 'device network tab, new PC')
    watch.expectClean()
  })

  test('Overview: top data users today link to the device and to the sorted list', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    const card = page.locator('div.rounded-lg').filter({ has: page.getByRole('heading', { name: 'Top data users today' }) })
    const rows = card.getByRole('listitem')
    await expect(rows).toHaveCount(5)
    await expect(rows.first()).toContainText(DOWN_UP)
    await a11yBothThemes(page, 'overview with top data users')
    await phone(page, 'overview')
    const host = (await rows.first().locator('span.font-mono').innerText()).trim()
    await rows.first().getByRole('link').click()
    await expect(page).toHaveURL(/\/devices\/\d+\?tab=network/)
    await expect(page.getByRole('heading', { name: host })).toBeVisible()
    await page.goto('/')
    await card.getByRole('link', { name: /All devices/ }).click()
    await expect(page).toHaveURL(/\/devices\?sort=data_today/)
    watch.expectClean()
  })

  test('Internet usage page: top sites, top devices, top data users; range switch; empty firewall state', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Internet usage' }).click()
    await expect(page.getByRole('heading', { name: 'Internet usage', level: 1 })).toBeVisible()
    await settle(page)
    const sites = page.getByRole('table', { name: 'Top sites' })
    await expect(sites.locator('tbody tr').first()).toBeVisible()
    await expect(sites).toContainText(/\.com/)
    await expect(page.getByRole('table', { name: 'Top devices on the internet' }).locator('tbody tr').first()).toBeVisible()
    await expect(page.getByRole('table', { name: 'Top data users by network cards' }).locator('tbody tr').first()).toBeVisible()
    await page.getByRole('radiogroup', { name: 'Period' }).getByRole('radio', { name: '7 days' }).click()
    await settle(page)
    await expect(page.getByText(/7 days through the firewalls:/)).toBeVisible()
    await a11yBothThemes(page, 'internet usage')
    await expectEnglishOnly(page, 'internet usage')
    await screenshot(page, 'data-usage-internet')
    await phone(page, 'internet usage')

    // No firewall logs yet: the page says how to turn them on.
    await page.route('**/api/sites?*', async (route) => {
      await route.fulfill({
        json: {
          range: 'today',
          source: 'none',
          as_of: new Date().toISOString(),
          last_log_at: null,
          total: { rx_bytes: 0, tx_bytes: 0, sessions: 0 },
          items: [],
          more: 0,
          top_devices: [],
        },
      })
    })
    await page.reload()
    await settle(page)
    await expect(page.getByText('No firewall traffic logs yet').first()).toBeVisible()
    await expect(page.getByText(/setup guide 04/).first()).toBeVisible() // plain words, no file path (QA 2026-10-04)
    await expectA11y(page, 'internet usage, no firewall logs')
    watch.expectClean()
  })
})
