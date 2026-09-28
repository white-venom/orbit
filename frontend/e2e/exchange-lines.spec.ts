// Trading lines (Phase 1): the Lines page shows one card per trading member with its provider lines,
// the segments carried, latency, loss, market-hours uptime and a Market open/closed chip; a trading line
// can be added (with its checker PC), edited and removed. Axe in light and dark, 375 px layout, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const NAME = 'E2E Member Tata'
const CHECKER = 'HO-SR-APP01'

async function themeCheck(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

interface ApiLine {
  id: number
  name: string
  kind: string
  member: string | null
  segments: string[]
  probe_ips: string[]
  market_hours: { start: string; end: string; days: number[] } | null
  latency_threshold_ms: number | null
  pair_role: string | null
  check_method: string | null
  check_device_name: string | null
}

async function findLine(page: Page): Promise<ApiLine | undefined> {
  const res = await page.request.get('/api/lines')
  return ((await res.json()) as { items: ApiLine[] }).items.find((l) => l.name === NAME)
}

test.describe('trading lines', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('one card per member with provider lines, segments, latency, loss, uptime and market chip', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/lines')
    await settle(page)
    await expect(page.getByRole('heading', { level: 1, name: 'Lines' })).toBeVisible()
    const section = page.getByRole('region', { name: 'Trading lines', exact: true })
    for (const member of ['Member A', 'Member B']) {
      const card = section.getByRole('region', { name: `${member} trading lines` })
      await expect(card.getByRole('heading', { level: 3, name: member })).toBeVisible()
      await expect(card.getByText(`${member} — primary Tata, backup Airtel`)).toBeVisible()
      await expect(card.getByText(/^Market (open|closed)$/)).toBeVisible()
      await expect(card.getByRole('button', { name: new RegExp(`^${member} Tata`) })).toBeVisible()
      await expect(card.getByRole('button', { name: new RegExp(`^${member} Airtel`) })).toBeVisible()
    }
    // Member A carries NSE, BSE and MCX, so its market hours run into the MCX evening session.
    const a = section.getByRole('region', { name: 'Member A trading lines' })
    await expect(a.getByRole('list', { name: 'Segments' }).getByRole('listitem')).toHaveText(['NSE', 'BSE', 'MCX'])
    await expect(a.getByText('Mon–Fri 09:00–23:30 IST')).toBeVisible()
    // The degraded Airtel line shows in words, on its card and on the member.
    await expect(a.getByText('Member A: Airtel degraded (high latency or packet loss)')).toBeVisible()
    await expect(a.getByRole('button', { name: /^Member A Airtel/ }).getByText('Degraded')).toBeVisible()
    await expect(section.getByRole('region', { name: 'Member B trading lines' }).getByText('All lines up')).toBeVisible()
    // A single line (no backup) is its own card.
    const colo = section.getByRole('region', { name: 'BSE colo trading lines' })
    await expect(colo.getByText('BSE colo — Tata (single line, no backup)')).toBeVisible()

    // The first trading line is selected; its details list the gateway IPs and the checker PC.
    await expect(page.getByRole('heading', { level: 2, name: 'Member A Tata' })).toBeVisible()
    await expect(page.getByText('Gateway IPs (pinged every 30 seconds)')).toBeVisible()
    await expect(page.getByText('172.19.10.1')).toBeVisible()
    await expect(page.getByText(CHECKER, { exact: true })).toBeVisible()
    await a.getByRole('button', { name: /^Member A Airtel/ }).click()
    await expect(page.getByRole('heading', { level: 2, name: 'Member A Airtel' })).toBeVisible()
    await expect(page.getByText(/% loss/).first()).toBeVisible()

    await expect(page.getByRole('region', { name: 'Internet lines', exact: true }).getByText('Jio Leased Line')).toBeVisible()
    await themeCheck(page, 'lines page')
    await expectEnglishOnly(page, 'lines page')
    await screenshot(page, 'trading-lines-1440-light')

    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await expectA11y(page, `lines page 375px (${theme})`)
      await expectNoOverflow(page, `lines page 375px ${theme}`)
    }
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    watch.expectClean()
  })

  test('overview shows trading lines first', async ({ page }) => {
    const watch = watchPage(page)
    const o = (await (await page.request.get('/api/overview')).json()) as {
      lines: { exchange: { total: number; up: number }; internet: { total: number; up: number } }
    }
    await page.goto('/')
    await settle(page)
    const tiles = page.locator('main').getByText(/^(Trading lines up|Systems up)$/)
    await expect(tiles.first()).toHaveText('Trading lines up')
    const tradingTile = page.getByRole('link', { name: /Trading lines up/ })
    await expect(tradingTile).toContainText(new RegExp(`${o.lines.exchange.up}\\s*of ${o.lines.exchange.total}`))
    await expect(page.getByRole('link', { name: /Internet lines up/ })).toContainText(`of ${o.lines.internet.total}`)
    await tradingTile.click()
    await expect(page).toHaveURL(/\/lines$/)
    watch.expectClean()
  })

  test('add, edit and remove a trading line', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/lines')
    await settle(page)
    await page.getByRole('button', { name: 'Add trading line' }).first().click()
    const add = page.getByRole('dialog', { name: 'Add trading line' })
    await expect(add).toBeVisible()
    await expect(add.getByLabel('Type')).toHaveValue('exchange')
    await expect(add.getByLabel('Checked from')).toHaveValue('agent')

    // Nothing typed: name, segments, IPs and the checker PC are asked for in plain words.
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(add.getByText('Name is required')).toBeVisible()
    await expect(add.getByText('Tick at least one segment the line carries')).toBeVisible()
    await expect(add.getByText('Enter at least one gateway IP to ping')).toBeVisible()
    await expect(add.getByText('Choose the PC that pings this line')).toBeVisible()

    await add.getByLabel('Name', { exact: true }).fill(NAME)
    await add.getByLabel('Member', { exact: true }).fill('E2E Member')
    await add.getByLabel('Provider', { exact: true }).fill('Tata')
    // Ticking NSE and MCX sets the market hours to the union of their sessions.
    await add.getByLabel('NSE', { exact: true }).check()
    await expect(add.getByLabel('Market closes')).toHaveValue('15:30')
    await add.getByLabel('MCX', { exact: true }).check()
    await expect(add.getByLabel('Market closes')).toHaveValue('23:30')
    await add.getByLabel('Gateway IPs to ping').fill('192.0.2.10, 2001:db8::1')
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(add.getByText('Not an IPv4 address: 2001:db8::1')).toBeVisible()
    await add.getByLabel('Gateway IPs to ping').fill('192.0.2.10\n192.0.2.11')
    const option = add.getByLabel('Checker PC').locator('option', { hasText: CHECKER })
    await expect(option).toHaveCount(1)
    await add.getByLabel('Checker PC').selectOption((await option.getAttribute('value'))!)
    await add.getByLabel('Role in the pair').selectOption('primary')
    await add.getByLabel('Market closes').fill('08:00')
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(add.getByText('The market must close after it opens (same day)')).toBeVisible()
    await add.getByLabel('Market closes').fill('23:30')
    await themeCheck(page, 'add trading line dialog')
    await expectEnglishOnly(page, 'add trading line dialog')
    await add.getByRole('button', { name: 'Add line' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} added` })).toBeVisible()
    await expect(add).toBeHidden()

    expect(await findLine(page)).toMatchObject({
      kind: 'exchange',
      member: 'E2E Member',
      segments: ['NSE', 'MCX'],
      probe_ips: ['192.0.2.10', '192.0.2.11'],
      market_hours: { start: '09:00', end: '23:30', days: [0, 1, 2, 3, 4] },
      latency_threshold_ms: 50,
      pair_role: 'primary',
      check_method: 'agent',
      check_device_name: CHECKER,
    })
    const card = page.getByRole('region', { name: 'E2E Member trading lines' })
    await expect(card.getByRole('button', { name: new RegExp(`^${NAME}`) })).toHaveAttribute('aria-pressed', 'true')
    await expect(card.getByText('E2E Member — Tata (single line, no backup)')).toBeVisible()
    await expect(page.getByRole('heading', { level: 2, name: NAME })).toBeVisible()

    // Edit: own latency limit and a Saturday session.
    await page.getByRole('button', { name: `Edit ${NAME}` }).click()
    const edit = page.getByRole('dialog', { name: `Edit ${NAME}` })
    await expect(edit.getByLabel('Gateway IPs to ping')).toHaveValue('192.0.2.10\n192.0.2.11')
    await expect(edit.getByLabel('MCX', { exact: true })).toBeChecked()
    await edit.getByLabel('Latency limit (ms)').fill('20')
    await edit.getByLabel('Sat').check()
    await themeCheck(page, 'edit trading line dialog')
    await page.setViewportSize({ width: 375, height: 812 })
    await expectA11y(page, 'edit trading line dialog 375px')
    await expectNoOverflow(page, 'edit trading line dialog 375px')
    await page.setViewportSize({ width: 1440, height: 900 })
    await edit.getByRole('button', { name: 'Save changes' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} saved` })).toBeVisible()
    expect(await findLine(page)).toMatchObject({
      latency_threshold_ms: 20,
      market_hours: { start: '09:00', end: '23:30', days: [0, 1, 2, 3, 4, 5] },
    })
    await expect(page.getByText('Mon–Sat 09:00–23:30 IST').first()).toBeVisible()
    const audit = await page.request.get('/api/audit', { params: { action: 'line.update' } })
    expect(((await audit.json()) as { items: { detail: Record<string, unknown> }[] }).items[0].detail).toMatchObject({ latency_threshold_ms: 20 })

    // Remove asks first and names the line.
    await page.getByRole('button', { name: `Remove ${NAME}` }).click()
    const confirm = page.getByRole('dialog', { name: `Remove ${NAME}?` })
    await expect(confirm).toContainText('Its ping checks are removed too.')
    await themeCheck(page, 'remove trading line dialog')
    await confirm.getByRole('button', { name: 'Remove line' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} removed` })).toBeVisible()
    expect(await findLine(page)).toBeUndefined()
    watch.expectClean()
  })
})
