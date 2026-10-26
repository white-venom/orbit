// Phase 2b reports and control pages on the demo data: Work hours and App usage (filters in the URL, the Excel link),
// the Compliance report (tiles, tables, the print layout, Excel), a message to PCs through the device picker and
// "Confirm it's you" to its job, and the Windows updates page to its job. axe in light and dark, 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { join } from 'node:path'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, SCREENSHOT_DIR, settle, watchPage } from './helpers'

const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function at375(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 812 })
  await settle(page)
  await expectNoOverflow(page, `${label} 375px`)
  await expectA11y(page, `${label} 375px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

async function confirmItsYou(page: Page) {
  const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
  await confirm.getByLabel('Your password').fill(ADMIN.password)
  await confirm.getByRole('button', { name: 'Confirm' }).click()
}

/** The Excel link works with the session and returns a spreadsheet. */
async function expectExcel(page: Page, name: string, path: RegExp) {
  const link = page.getByRole('link', { name })
  // Wait for the link to follow the new filter (read too early it still had the old range: 26 Oct 2026).
  await expect(link).toHaveAttribute('href', path)
  const href = await link.getAttribute('href')
  const res = await page.request.get(href!)
  expect(res.status()).toBe(200)
  expect(res.headers()['content-type']).toBe(XLSX)
  expect(res.headers()['content-disposition']).toContain('attachment; filename="orbit-')
}

test.describe('reports, messages and Windows updates', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('work hours and app usage: filters in the URL and the Excel link', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Work hours' }).click()
    await expect(page).toHaveURL(/\/reports\/work-hours/)
    await expect(page.getByRole('heading', { level: 1, name: 'Work hours' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('keyboard or mouse used within 5 minutes', { exact: false })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Work hours per user' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Work hours per day' })).toBeVisible()

    // Period: this month, then a custom range; the filters live in the URL and the Excel link follows them.
    const period = page.getByRole('radiogroup', { name: 'Period' })
    await period.getByRole('radio', { name: 'This month' }).click()
    await expect(page).toHaveURL(/from=\d{4}-\d{2}-01/)
    await settle(page)
    await expectExcel(page, 'Download Excel', /^\/api\/reports\/work-hours\.xlsx\?from=\d{4}-\d{2}-01&to=\d{4}-\d{2}-\d{2}$/)
    await period.getByRole('radio', { name: 'Custom' }).click()
    await page.getByLabel('From', { exact: true }).fill('2026-09-28')
    await page.getByLabel('To', { exact: true }).fill('2026-09-20')
    await expect(page.getByRole('alert')).toHaveText('The end date is before the start date')
    await page.getByLabel('To', { exact: true }).fill('2026-09-30')
    await expect(page.getByRole('alert')).toHaveCount(0)
    await page.getByLabel('Branch').selectOption({ label: 'Branch 1' })
    await expect(page).toHaveURL(/branch=\d+/)
    await settle(page)
    await expectExcel(page, 'Download Excel', /from=2026-09-28&to=2026-09-30&branch_id=\d+/)
    // Every row shown is in Branch 1 (or the table says there is nothing).
    const days = page.getByRole('table', { name: 'Work hours per day' })
    const rows = days.getByRole('row')
    if ((await rows.count()) > 1) await expect(days.getByText('Head Office')).toHaveCount(0)
    await bothThemes(page, 'work hours')
    await expectEnglishOnly(page, 'work hours')
    await screenshot(page, 'work-hours-1440-light')
    await at375(page, 'work hours')

    // ---- app usage
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'App usage' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'App usage' })).toBeVisible()
    await settle(page)
    const top = page.getByRole('list', { name: 'Top apps', exact: true })
    const none = page.getByText('No app usage in this period')
    await expect(top.or(none.first())).toBeVisible()
    await page.getByRole('radiogroup', { name: 'Period' }).getByRole('radio', { name: 'This week' }).click()
    await settle(page)
    await expect(page.getByRole('table', { name: 'App usage per user' })).toBeVisible()
    await expectExcel(page, 'Download Excel', /^\/api\/reports\/app-usage\.xlsx\?from=/)
    await bothThemes(page, 'app usage')
    await expectEnglishOnly(page, 'app usage')
    await at375(page, 'app usage')

    // Downloads are audited.
    const audit = await page.request.get('/api/audit', { params: { action: 'report.work_hours_download' } })
    expect(((await audit.json()) as { items: unknown[] }).items.length).toBeGreaterThanOrEqual(2)
    watch.expectClean()
  })

  test('compliance report: tiles, tables, print layout and Excel', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/reports/compliance')
    await expect(page.getByRole('heading', { level: 1, name: 'Compliance report' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('Generated by')).toBeVisible()
    await expect(page.getByText('All branches')).toBeVisible()
    await expect(page.getByText('PCs and servers', { exact: true }).first()).toBeVisible()
    await expect(page.getByRole('table', { name: 'Asset list' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Windows updates pending' })).toBeVisible()
    // Phase 3: restriction compliance per PC (the demo has one PC that went silent after a drift).
    const rx = page.getByRole('table', { name: 'Restriction compliance per device' })
    await expect(rx).toBeVisible()
    await expect(rx.getByText('Silent', { exact: true })).toBeVisible()
    await expect(rx.getByText(/USB storage/).first()).toBeVisible() // the demo's active unlock
    await expect(page.getByText('Restrictions compliant', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Print / Save as PDF' })).toBeEnabled()
    await expectExcel(page, 'Download Excel', /^\/api\/reports\/compliance\.xlsx$/)

    // Firm name (super admin): shown in the report header.
    await page.getByRole('button', { name: 'Firm name' }).click()
    const dlg = page.getByRole('dialog', { name: 'Firm name on reports' })
    await dlg.getByLabel('Firm name').fill('Demo Broking Ltd')
    watch.allow(/^\/api\/reports\/settings$/, 403) // "confirm it's you" first
    await dlg.getByRole('button', { name: 'Save' }).click()
    await confirmItsYou(page)
    await expect(dlg).toHaveCount(0)
    await expect(page.getByText('Demo Broking Ltd', { exact: true })).toBeVisible()

    await bothThemes(page, 'compliance')
    await expectEnglishOnly(page, 'compliance')
    await screenshot(page, 'compliance-1440-light')
    await page.screenshot({ path: join(SCREENSHOT_DIR, 'compliance-top-1440-light.png'), animations: 'disabled' })

    // Print: no menu, no buttons, the report stays.
    await page.emulateMedia({ media: 'print' })
    await expect(page.locator('aside')).toBeHidden()
    await expect(page.getByRole('button', { name: 'Print / Save as PDF' })).toBeHidden()
    await expect(page.getByText('Generated by')).toBeVisible()
    await expect(page.getByRole('table', { name: 'Asset list' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Restriction compliance per device' })).toBeVisible()
    await page.emulateMedia({ media: 'screen' })
    await expect(page.locator('aside')).toBeVisible()
    await at375(page, 'compliance')
    watch.expectClean()
  })

  test('message to PCs: compose, preview, confirm, follow the job', async ({ page }) => {
    test.setTimeout(240_000)
    const watch = watchPage(page)
    await page.goto('/control/messages')
    await expect(page.getByRole('heading', { level: 1, name: 'Messages to PCs' })).toBeVisible()
    await settle(page)

    // Checks before anything is sent.
    await page.getByRole('button', { name: 'Send message' }).click()
    await expect(page.getByText('Write a message')).toBeVisible()

    await page.getByLabel('Find by name').fill('HO-R1-PC0')
    await page.getByRole('button', { name: 'Select all shown' }).click()
    await expect(page.getByText(/^\d+ devices selected/)).toBeVisible()
    await page.getByLabel('Message', { exact: true }).fill('The trading server restarts at 18:00.\nPlease save your "work".')
    const preview = page.getByLabel('Preview of the message')
    await expect(preview).toContainText("The trading server restarts at 18:00. Please save your 'work'.")
    await page.getByLabel('Show for').selectOption('10')
    await expect(page.getByText('Shown for 10 minutes, or until the user clicks OK.', { exact: false })).toBeVisible()
    await bothThemes(page, 'messages compose')
    await expectEnglishOnly(page, 'messages compose')
    await screenshot(page, 'messages-1440-light')

    // Rooms instead of PCs: the room list comes from the tree.
    const sendTo = page.getByRole('radiogroup', { name: 'Send to' })
    await sendTo.getByRole('radio', { name: 'Rooms' }).click()
    await expect(page.getByRole('group', { name: 'Rooms' })).toBeVisible()
    await sendTo.getByRole('radio', { name: 'Pick PCs' }).click()

    watch.allow(/^\/api\/messages$/, 403) // "confirm it's you" first
    await page.getByRole('button', { name: 'Send message' }).click()
    await confirmItsYou(page)
    await expect(page).toHaveURL(/\/control\/jobs\/\d+$/)
    await expect(page.getByRole('heading', { level: 1, name: /^Message to \d+ devices:/ })).toBeVisible()
    const results = page.getByRole('table', { name: 'Result on each device' })
    await expect(results.getByText('Done', { exact: true }).first()).toBeVisible({ timeout: 150_000 })
    await expect(page.getByText("The trading server restarts at 18:00. Please save your 'work'.").first()).toBeVisible()

    // The recent list shows it.
    await page.goto('/control/messages')
    await settle(page)
    await expect(page.getByRole('table', { name: 'Recent messages' }).getByText('The trading server restarts at 18:00.', { exact: false })).toBeVisible()
    await at375(page, 'messages')
    watch.expectClean()
  })

  test('Windows updates: pick PCs, options, confirm, job', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/control/windows-updates')
    await expect(page.getByRole('heading', { level: 1, name: 'Windows updates' })).toBeVisible()
    await settle(page)
    const table = page.getByRole('table', { name: 'PCs and their Windows updates' })
    await expect(table).toBeVisible()
    await expect(page.getByText('Pick the PCs to update.')).toBeVisible()

    await page.getByRole('button', { name: 'Install updates' }).click()
    await expect(page.getByRole('alert')).toHaveText('Pick at least one PC')
    await page.getByLabel('Only PCs with pending updates').click() // show every PC
    await page.getByLabel('Find by name').fill('HO-R2-PC01')
    await table.getByRole('checkbox', { name: 'Pick HO-R2-PC01' }).click()
    await page.getByLabel('Which updates').selectOption('security')
    await page.getByLabel('Restart after install, where Windows needs it').click()
    await expect(page.getByText('Installs security updates on 1 PC as SYSTEM, then restart', { exact: false })).toBeVisible()
    await bothThemes(page, 'windows updates')
    await expectEnglishOnly(page, 'windows updates')
    await screenshot(page, 'windows-updates-1440-light')

    watch.allow(/^\/api\/windows-updates$/, 403) // "confirm it's you" first
    await page.getByRole('button', { name: 'Install updates on 1 PC' }).click()
    await confirmItsYou(page)
    await expect(page).toHaveURL(/\/control\/jobs\/\d+$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Windows security updates on HO-R2-PC01 + restart' })).toBeVisible()
    await expect(page.getByText('Security, critical and antivirus definition updates')).toBeVisible()
    await page.goto('/control/windows-updates')
    await settle(page)
    await at375(page, 'windows updates')
    watch.expectClean()
  })

  test('security page: the security-status tiles and their issues', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/security')
    await expect(page.getByRole('heading', { level: 1, name: 'Security' })).toBeVisible()
    await settle(page)
    // Each tile is a link to its issues.
    for (const label of ['Disk not encrypted', 'Screen lock off or too long', 'Windows Firewall off', 'More than 2 local admins'])
      await expect(page.getByRole('link', { name: new RegExp(`^${label} \\d`) })).toBeVisible()
    await page.getByRole('link', { name: /^Windows Firewall off \d/ }).click()
    await expect(page).toHaveURL(/kind=firewall_off/)
    await expect(page.getByLabel('Issue type')).toHaveValue('firewall_off')
    await bothThemes(page, 'security')
    await page.screenshot({ path: join(SCREENSHOT_DIR, 'security-status-1440-light.png'), animations: 'disabled' })
    await at375(page, 'security')
    watch.expectClean()
  })
})