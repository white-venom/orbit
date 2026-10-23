// Request 149: Admin → Server errors (super admins). The demo data has two kinds of errors (one open, one resolved):
// the list with its storage line, search and the open / resolved / all filter, the traceback dialog, "Mark resolved",
// and deleting with "Confirm it's you". axe in light and dark, 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test.describe('server errors', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('list, filter, traceback, resolve and delete', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/admin/server-errors')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Server errors' })).toBeVisible()
    await expect(page.getByText(/\d+ open · \d+ resolved · [\d.]+ [KM]B used\. Kept until you delete them/)).toBeVisible()
    const table = page.getByRole('table', { name: 'Server errors' })
    await expect(table.getByRole('row').filter({ hasText: 'KeyError' })).toBeVisible()
    await expect(table.getByRole('row').filter({ hasText: 'TimeoutError' })).toHaveCount(0)
    await bothThemes(page, 'server errors')
    await expectEnglishOnly(page, 'server errors')
    await screenshot(page, 'server-errors-1440-light')

    // All, then search.
    await page.getByLabel('Show').selectOption('all')
    await expect(table.getByRole('row').filter({ hasText: 'TimeoutError' })).toBeVisible()
    await page.getByLabel('Search server errors').fill('zabbix')
    await expect(table.getByRole('row').filter({ hasText: 'KeyError' })).toHaveCount(0)
    await expect(table.getByRole('row').filter({ hasText: 'GET /api/devices' })).toBeVisible()
    await page.getByLabel('Search server errors').fill('')

    // The traceback, then "Mark resolved".
    await table.getByRole('row').filter({ hasText: 'KeyError' }).click()
    const dlg = page.getByRole('dialog', { name: 'KeyError' })
    await expect(dlg.getByLabel('Traceback')).toContainText("KeyError: 'cpu'")
    await bothThemes(page, 'server error dialog')
    await dlg.getByRole('button', { name: 'Mark resolved' }).click()
    await expect(dlg.getByText('Resolved by admin')).toBeVisible()
    await expect(dlg.getByRole('button', { name: 'Mark resolved' })).toHaveCount(0)
    await dlg.getByRole('button', { name: 'Close' }).click()

    // 375 px.
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'server errors 375px')
    await page.setViewportSize({ width: 1440, height: 900 })

    // Delete all resolved: asks "Confirm it's you".
    watch.allow(/^\/api\/server-errors\/clear$/, 403)
    await page.getByRole('button', { name: 'Delete all resolved' }).click()
    const ask = page.getByRole('dialog', { name: 'Delete all resolved server errors?' })
    await ask.getByRole('button', { name: 'Delete resolved' }).click()
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByRole('status').filter({ hasText: /Deleted \d+ errors?/ })).toBeVisible()
    await expect(table.getByRole('row').filter({ hasText: 'TimeoutError' })).toHaveCount(0)
    await expect(table.getByRole('row').filter({ hasText: 'KeyError' })).toHaveCount(0)
    await expect(page.getByText(/ 0 resolved · /)).toBeVisible()
    watch.expectClean()
  })
})
