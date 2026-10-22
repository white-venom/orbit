// Live-audit fixes: the network chart draws with real (offset) Zabbix timestamps, Networks rows open the devices
// with any IP in the network, open ports are grouped per service with filtering severity chips, risky software,
// tables that fit their cards at 1440 px, Agent updates wording and the Firewalls empty state.
// axe in light and dark, English only, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage, openAllSections } from './helpers'

async function a11yBothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400)
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} ${theme}`)
  }
}

async function onPhone(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 800 })
  await page.waitForTimeout(300)
  await expectNoOverflow(page, `${label} at 375 px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

/** Tables whose content is wider than their card (they would need sideways scrolling), with the widths. */
async function tablesWiderThanCard(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('main table'))
      .map((t) => {
        const box = t.parentElement as HTMLElement
        const name = t.querySelector('caption')?.textContent ?? t.querySelector('th')?.textContent ?? 'table'
        return box.scrollWidth > box.clientWidth + 1 ? `${name}: ${box.scrollWidth}px in ${box.clientWidth}px` : ''
      })
      .filter(Boolean),
  )
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get(`/api/devices?q=${encodeURIComponent(hostname)}&limit=5`)
  const items = ((await res.json()) as { items: { id: number; hostname: string }[] }).items
  return items.find((d) => d.hostname === hostname)!.id
}

test.describe('Live-audit fixes', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('network chart draws both lines when download and upload are seconds apart', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-PC01')
    // Real Zabbix data: every item has its own collection offset (download :37, upload :39).
    const minute = Math.floor(Date.now() / 60_000) * 60_000
    const series = (offsetS: number, value: number) =>
      Array.from({ length: 60 }, (_, i) => [new Date(minute - (59 - i) * 60_000 + offsetS * 1000).toISOString(), value + (i % 5) * 1e6])
    await page.route(/\/api\/devices\/\d+\/metrics\?metric=(rx|tx)/, async (route) => {
      const metric = new URL(route.request().url()).searchParams.get('metric')!
      await route.fulfill({ json: { metric, unit: 'bps', points: metric === 'rx' ? series(37, 60e6) : series(39, 4e6) } })
    })
    await page.goto(`/devices/${id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-R1-PC01' })).toBeVisible()
    await settle(page)
    const chart = page.getByRole('img', { name: 'Download and Upload over 24h' })
    await expect(chart).toBeVisible()
    const paths = chart.locator('path.recharts-line-curve')
    await expect(paths).toHaveCount(2)
    for (const d of await paths.evaluateAll((els) => els.map((e) => e.getAttribute('d') ?? ''))) {
      expect(d, 'a drawn line, not isolated points').toMatch(/[LC]/)
    }
    // CPU and memory still draw.
    await expect(page.getByRole('img', { name: 'CPU over 24h' }).locator('path.recharts-line-curve')).toHaveCount(1)
    await a11yBothThemes(page, 'device overview chart')
    await screenshot(page, 'ui-fixes-network-chart')
    watch.expectClean()
  })

  test('a Networks row lists every device with an IP in it, with a clearable chip', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/networks')
    await settle(page)
    // "Where networks are used": tiles only, no grey filler cells.
    const tiles = page.getByRole('list', { name: 'Devices per network purpose' })
    await expect(tiles).toBeVisible()
    expect(await tiles.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe('rgba(0, 0, 0, 0)')
    expect(await tablesWiderThanCard(page)).toEqual([])
    await a11yBothThemes(page, 'networks')

    const row = page.getByRole('table', { name: 'Networks' }).locator('tbody tr').filter({ hasText: '192.168.72.0/24' })
    const total = Number((await row.getByText(/^\d+\/\d+$/).textContent())!.split('/')[1])
    await row.click()
    await expect(page).toHaveURL(/\/devices\?network=192\.168\.72\.0%2F24$/)
    await settle(page)
    const chip = page.getByRole('button', { name: 'Clear filter: Network: 192.168.72.0/24' })
    await expect(chip).toBeVisible()
    const rows = page.getByRole('table', { name: 'Devices' }).locator('tbody tr')
    await expect(rows).toHaveCount(total)
    // Its main IP is on the office LAN; its second network card is on the trading LAN.
    await expect(rows.filter({ hasText: 'HO-R1-SPC01' })).toHaveCount(1)
    await expectEnglishOnly(page, 'devices in a network')
    await onPhone(page, 'devices in a network')
    await chip.click()
    await expect(page).not.toHaveURL(/network=/)
    watch.expectClean()
  })

  test('open ports: one row per service, risky first, severity chips filter', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-PC01')
    const listeners = [
      ['tcp', 3389, '0.0.0.0', 'svchost'],
      ['tcp', 3389, '::', 'svchost'],
      ['udp', 3389, '0.0.0.0', 'svchost'],
      ['udp', 3389, '::', 'svchost'],
      ...Array.from({ length: 30 }, (_, i) => ['tcp', 49664 + i, '0.0.0.0', 'lsass']),
      ['tcp', 5900, '0.0.0.0', 'vncserver'],
      ['tcp', 5900, '::', 'vncserver'],
      ['tcp', 139, '192.168.5.68', 'System'],
      ['tcp', 139, '192.168.72.68', 'System'],
    ].map(([proto, port, address, process]) => ({ proto, port, address, process }))
    const risk = (proto: string, port: number, address: string, name: string, severity: string, process = 'svchost') => ({
      proto,
      port,
      address,
      process,
      name,
      severity,
      reason: `${name} is open.`,
      fix: `Close ${name}.`,
    })
    await page.route(new RegExp(`/api/devices/${id}$`), async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as Record<string, unknown>
      body.open_ports = listeners
      body.risky_ports = [
        risk('tcp', 5900, '0.0.0.0', 'VNC', 'critical', 'vncserver'),
        risk('tcp', 5900, '::', 'VNC', 'critical', 'vncserver'),
        ...['0.0.0.0', '::'].flatMap((a) => [risk('tcp', 3389, a, 'Remote Desktop (RDP)', 'warning'), risk('udp', 3389, a, 'Remote Desktop (RDP)', 'warning')]),
        risk('tcp', 139, '192.168.5.68', 'NetBIOS file sharing', 'warning', 'System'),
        risk('tcp', 139, '192.168.72.68', 'NetBIOS file sharing', 'warning', 'System'),
      ]
      body.software = [
        // The demo PC's own Mesh Agent row has an install date counted back from today, which can land on the date
        // checked below: drop it so the test doesn't depend on today's date.
        ...((body.software as { name?: string }[]) ?? []).filter((s) => s.name !== 'Mesh Agent'),
        { name: 'UltraViewer', version: '6.6', publisher: 'DucFabulous', installed_on: null },
        { name: 'Mesh Agent', version: '2026-02-16 06:13:44.000+05:30', publisher: '', installed_on: null },
      ]
      body.risky_software = [
        {
          name: 'UltraViewer',
          version: '6.6',
          rule: 'UltraViewer',
          category: 'remote_control',
          severity: 'critical',
          reason: 'UltraViewer lets someone outside the office see and control this machine without IT knowing.',
          fix: 'Uninstall UltraViewer (Settings → Apps). Use Orbit remote access instead.',
        },
      ]
      await route.fulfill({ response: res, json: body })
    })
    await page.goto(`/devices/${id}`)
    await settle(page)
    // 38 listeners, 34 services (3389 on TCP + UDP are two services; IPv4 + IPv6 and both cards are one).
    const tab = page.getByRole('tab', { name: /^Open ports/ })
    await expect(tab).toHaveText(/^Open ports\s*34$/)
    await tab.click()
    const table = page.getByRole('table', { name: 'Open ports' })
    const rows = table.locator('tbody tr')
    await expect(rows.first()).toContainText('5900')
    await expect(rows.first()).toContainText('Critical')
    await expect(rows.first()).toContainText('All addresses')
    await expect(rows.filter({ hasText: '3389' })).toHaveCount(2)
    await expect(rows.filter({ hasText: '139' }).first()).toContainText('192.168.5.68')
    await a11yBothThemes(page, 'open ports grouped')

    const critical = page.getByRole('button', { name: 'Show only 1 critical' })
    await critical.click()
    await expect(critical).toHaveAttribute('aria-pressed', 'true')
    await expect(rows).toHaveCount(1)
    await page.getByRole('button', { name: 'Show all 34' }).click()
    await expect(rows).toHaveCount(34)
    await expectEnglishOnly(page, 'open ports')
    await screenshot(page, 'ui-fixes-open-ports')

    // Risky software is flagged; a date-time "version" shows as a date.
    await page.getByRole('tab', { name: /^Software/ }).click()
    const sw = page.getByRole('table', { name: 'Installed software' }).locator('tbody tr')
    await expect(sw.first()).toContainText('UltraViewer')
    await expect(page.getByText('1 risky program:')).toBeVisible()
    await sw.first().getByRole('button', { name: /Why and how to fix/ }).click()
    await expect(page.getByRole('dialog', { name: 'UltraViewer: remote-control tool' })).toContainText('How to fix:')
    await page.keyboard.press('Escape')
    await page.getByLabel('Search software').fill('Mesh Agent')
    await expect(sw.filter({ hasText: '16 Feb 2026' })).toHaveCount(1)
    await expect(sw.filter({ hasText: '06:13:44' })).toHaveCount(0)
    await page.getByLabel('Search software').fill('')
    await a11yBothThemes(page, 'software with risky program')
    await onPhone(page, 'software tab')
    watch.expectClean()
  })

  test('security, networks and locations tables fit their cards at 1440 px', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/security')
    await settle(page)
    expect(await tablesWiderThanCard(page)).toEqual([])
    // Every severity badge is fully visible (never "Crit" / "War").
    const badges = page.getByRole('table', { name: 'Risky ports' }).locator('tbody tr td:nth-child(3)')
    for (const cut of await badges.evaluateAll((els) => els.map((e) => e.scrollWidth > e.clientWidth + 1))) expect(cut).toBe(false)
    // "of N" on issues, antivirus (new), updates, activation and disk health (Phase 2), and the four security-status
    // tiles (Phase 2b: disk encryption, screen lock, Windows Firewall, local admins), and restrictions (Phase 3).
    await expect(page.getByText(/^of \d+$/)).toHaveCount(10)
    await expect(page.getByRole('combobox', { name: 'Issue type' }).locator('option', { hasText: 'Risky software' })).toHaveCount(1)
    await a11yBothThemes(page, 'security')
    await expectEnglishOnly(page, 'security')
    await screenshot(page, 'ui-fixes-security')
    await onPhone(page, 'security')

    await page.goto('/locations')
    await settle(page)
    expect(await tablesWiderThanCard(page)).toEqual([])
    await a11yBothThemes(page, 'locations')
    watch.expectClean()
  })

  test('agent updates: one state per tile, a reason for "not checking in", Branch → Room', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/admin/agent-updates')
    await settle(page)
    await openAllSections(page)
    await expect(page.getByText('Not checking in', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('No update planned', { exact: true }).first()).toBeVisible()
    await page.getByRole('combobox', { name: 'Filter by status' }).selectOption('not_checking_in')
    await expect(page.getByText('Agent 0.1.0 has no updater — reinstall with the current installer').first()).toBeVisible()
    await expect(page.getByRole('table', { name: 'Agent update status per device' })).toContainText(' → ')
    await expect(page.getByRole('table', { name: 'Agent update status per device' })).not.toContainText(' / ')
    await a11yBothThemes(page, 'agent updates')
    await expectEnglishOnly(page, 'agent updates')
    await onPhone(page, 'agent updates')
    watch.expectClean()
  })

  test('firewalls: the empty state names the prep guide', async ({ page }) => {
    const watch = watchPage(page)
    await page.route('**/api/firewalls', async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { items: unknown[] }
      await route.fulfill({ response: res, json: { ...body, items: [] } })
    })
    await page.goto('/firewalls')
    await settle(page)
    await expect(page.getByText('No firewalls added yet')).toBeVisible()
    await expect(page.getByText(/setup guide 04/).first()).toBeVisible() // plain words, no file path (QA 2026-10-04)
    await a11yBothThemes(page, 'firewalls empty')
    await expectEnglishOnly(page, 'firewalls empty')
    watch.expectClean()
  })
})
