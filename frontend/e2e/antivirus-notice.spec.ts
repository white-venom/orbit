// Request 139: the antivirus notice on the device page (demo PCs with 360 and Quick Heal), its "Show everything"
// dialog and the Admin > Antivirus guides page. Checks axe in light and dark, English only, no sideways scroll at 375 px.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get('/api/devices', { params: { limit: 500 } })
  const found = ((await res.json()).items as { id: number; hostname: string }[]).find((d) => d.hostname === hostname)
  expect(found, `demo PC ${hostname}`).toBeTruthy()
  return found!.id
}

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400)
    await expectA11y(page, `${label} (${theme})`)
  }
}

test.describe('antivirus notice', () => {
  test('device page: 360 and Quick Heal notices, everything dialog', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    const id360 = await deviceId(page, 'BR1-R2-PC08')
    await page.goto(`/devices/${id360}`)
    await settle(page)
    const notice = page.getByTestId('av-notice')
    await expect(notice).toContainText('360 Total Security is on this PC')
    await expect(notice).toContainText('May affect: install, updates, self-repair, monitoring, remote control, blocks')
    await notice.getByRole('button', { name: 'Show everything' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText('PC Helper may not install')).toBeVisible()
    await expect(dialog.getByText(/Trust List/).first()).toBeVisible()
    await expect(dialog.getByText('C:\\Program Files\\Orbit', { exact: true })).toBeVisible()
    await expect(dialog.getByText(/Steps checked on 2026-10-24 with 360 Total Security/)).toBeVisible()
    await expect(dialog.getByRole('link', { name: /Vendor's own help/ })).toHaveAttribute('href', /^https:\/\//)
    await expect(dialog.getByTestId('av-guide-video')).toHaveAttribute('src', '/av-guides/360/how-to.webm')
    // The step screenshots are real files that load.
    const shot = dialog.getByRole('img', { name: 'The menu at the top right, with Settings' })
    await shot.scrollIntoViewIfNeeded()
    await expect.poll(() => shot.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(1366)
    await bothThemes(page, 'Antivirus dialog')
    await expectEnglishOnly(page, 'Antivirus dialog')
    // A click enlarges it in a dialog on top; Escape closes only that one.
    await dialog.getByRole('button', { name: 'Enlarge: The menu at the top right, with Settings' }).click()
    const big = page.getByRole('dialog', { name: 'The menu at the top right, with Settings' })
    await expect(big.getByRole('img', { name: 'The menu at the top right, with Settings' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(big).toHaveCount(0)
    await expect(page.getByRole('dialog', { name: '360 Total Security and PC Helper' })).toBeVisible()
    await page.keyboard.press('Escape')

    const idQh = await deviceId(page, 'HO-R2-PC15')
    await page.goto(`/devices/${idQh}`)
    await settle(page)
    await expect(page.getByTestId('av-notice')).toContainText('Quick Heal Total Security is on this PC')
    await bothThemes(page, 'Antivirus notice')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'Antivirus notice at 375 px')
    watch.expectClean()
  })

  test('guides page: pick a product, search, the menu trail and Copy all', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/admin/antivirus-guides')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Antivirus guides' })).toBeVisible()
    await expect(page.getByRole('button', { name: /Quick Heal/ })).toBeVisible()
    // Request 168: a product list on the left, the chosen guide on the right; the choice is in the URL.
    const products = page.getByRole('list', { name: 'Antivirus products' })
    await products.getByRole('button', { name: /^360 Total Security/ }).click()
    await expect(page).toHaveURL(/product=360/)
    await expect(products.getByRole('button', { name: /^360 Total Security/ })).toHaveAttribute('aria-current', 'true')
    const guide = page.getByRole('article', { name: '360 Total Security' })
    await expect(guide.getByRole('navigation', { name: 'Where in 360 Total Security' })).toContainText('Trust List')
    await expect(guide.getByRole('button', { name: 'Copy all' })).toBeVisible()
    await expect(guide.getByRole('list', { name: 'Steps for 360 Total Security' }).locator('> li')).not.toHaveCount(0)
    await page.reload()
    await settle(page)
    await expect(page.getByRole('article', { name: '360 Total Security' })).toBeVisible()
    // The Orbit-side walkthrough is closed until opened.
    await expect(page.getByTestId('av-orbit-flow')).toHaveCount(0)
    await page.getByLabel('Search antivirus guides').fill('kasper')
    await expect(page.getByRole('button', { name: /Kaspersky/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /Quick Heal/ })).toHaveCount(0)
    await expect(page.getByText(/Manage exclusions/).first()).toBeVisible()
    await page.getByLabel('Search antivirus guides').fill('K7')
    await expect(page.getByText(/Steps checked on 2026-10-24 with K7 Total Security/)).toBeVisible()
    await expect(page.getByRole('img', { name: /Exclude List/ }).first()).toBeVisible()
    await bothThemes(page, 'Antivirus guides page')
    await expectEnglishOnly(page, 'Antivirus guides page')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'Antivirus guides at 375 px')
    watch.expectClean()
  })
})
