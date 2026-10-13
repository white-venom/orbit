// T2 + T1a: the device page's "Access history" card (every request to join and every decision on it, with the install
// code's NAME, the agent / Setup versions, who and when; light and dark, 375 px) and the Pending list's "Code" and
// "Agent version" columns. Demo data: HO-R2-PC03 came through Orbit Setup and was approved; DESKTOP-7GH2K1Q waits on
// Pending with the demo code "New PCs in Head Office".
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'
import { keepSalesDeskPending } from './pending-fixtures'

interface Dev {
  id: number
  hostname: string
}

async function deviceId(page: Page, hostname: string, path = '/api/devices?limit=500'): Promise<number> {
  const res = await page.request.get(path)
  expect(res.ok()).toBeTruthy()
  const d = ((await res.json()).items as Dev[]).find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

async function themes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(250)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test.describe('Access history', () => {
  test('the device page lists every request and decision, newest first', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R2-PC03')
    await page.goto(`/devices/${id}`)
    await settle(page)
    const card = page.getByTestId('access-history')
    await card.scrollIntoViewIfNeeded()
    await expect(card.getByRole('heading', { name: 'Access history' })).toBeVisible()
    const entries = card.getByRole('listitem')
    await expect(entries).toHaveCount(2) // newest first: approved, then asked to join
    await expect(entries.nth(0)).toContainText('Approved')
    await expect(entries.nth(0)).toContainText('By admin')
    await expect(entries.nth(1)).toContainText('Asked to join')
    await expect(entries.nth(1)).toContainText('By Orbit Setup')
    await expect(entries.nth(1)).toContainText(/Agent [\d.]+ · Setup 0\.2\.6/) // the demo's agent version
    await expect(entries.nth(1)).toContainText('No install code') // approved demo PCs came without a code
    await expect(card).toContainText('Head Office → Sales')
    // Never an install code itself (8 characters with dashes like K7P-4QX-M2).
    expect(await card.innerText()).not.toMatch(/\b[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{2}\b/)
    await themes(page, 'access history')
    await expectEnglishOnly(page, 'device page with access history')

    await page.setViewportSize({ width: 375, height: 800 })
    await page.reload()
    await settle(page)
    await page.getByTestId('access-history').scrollIntoViewIfNeeded()
    await expect(page.getByTestId('access-history').getByText('Approved')).toBeVisible()
    await expectNoOverflow(page, 'device page with access history at 375 px')
    await watch.expectClean()
  })

  test('Pending shows the code name and the agent version of each request', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await keepSalesDeskPending(page) // features.spec.ts approves it
    // Wide screens: their own columns.
    await page.setViewportSize({ width: 1600, height: 900 })
    await page.goto('/pending')
    await settle(page)
    const table = page.getByRole('table', { name: 'Pending devices' })
    await expect(table.getByRole('columnheader', { name: 'Code' })).toBeVisible()
    await expect(table.getByRole('columnheader', { name: 'Agent version' })).toBeVisible()
    const row = table.getByRole('row', { name: /DESKTOP-7GH2K1Q/ })
    await expect(row).toContainText('New PCs in Head Office')
    await expect(row).toContainText('Setup 0.2.6')
    // 1440 px: under the request's time, so the table still fits its card.
    await page.setViewportSize({ width: 1440, height: 900 })
    await expect(table.getByRole('columnheader', { name: 'Code' })).toBeHidden()
    await expect(row.getByText('Code: New PCs in Head Office')).toBeVisible()
    await expect(row.getByText(/^Agent [\d.]+ · Setup 0\.2\.6$/)).toBeVisible()
    // The search finds it by the code's name.
    await page.getByRole('searchbox', { name: 'Search devices waiting for approval' }).fill('new pcs in head')
    await expect(table.getByRole('row', { name: /DESKTOP-7GH2K1Q/ })).toBeVisible()
    await watch.expectClean()
  })
})
