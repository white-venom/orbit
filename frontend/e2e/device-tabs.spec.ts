import { expect, test } from '@playwright/test'
import { apiLogin } from './helpers'

test('device detail tabs have no inner scrollbar and stay pinned while scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 1054, height: 760 })
  await apiLogin(page)
  await page.goto('/devices')
  await page.locator('tbody tr[tabindex="0"]').first().click()
  const tabs = page.getByRole('tablist')
  await expect(tabs).toBeVisible()

  // No vertical overflow inside the tab bar (that produced the tiny up/down scrollbar).
  const inner = await tabs.evaluate((el) => ({ sh: el.scrollHeight, ch: el.clientHeight }))
  expect(inner.sh).toBeLessThanOrEqual(inner.ch)

  // Scrolling the page keeps the tab bar at the top.
  await page.locator('main').evaluate((m) => m.scrollTo(0, 600))
  await expect.poll(async () => (await tabs.boundingBox())!.y).toBeLessThan(80)
  const mainTop = (await page.locator('main').boundingBox())!.y
  expect((await tabs.boundingBox())!.y).toBeGreaterThanOrEqual(mainTop - 1)
})

test('overview tab: usage card keeps its own height and stays in view on wide screens', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 })
  await apiLogin(page)
  await page.goto('/devices')
  await page.locator('tbody tr[tabindex="0"]').first().click()
  const usage = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Usage' }) }).first()
  await expect(usage).toBeVisible()
  const before = (await usage.boundingBox())!
  // The card is not stretched to the height of the (longer) right column.
  const cardHeight = before.height
  const content = await usage.evaluate((el) => el.scrollHeight)
  expect(cardHeight).toBeLessThanOrEqual(content + 2)

  // Scroll far down: the usage card is still on screen under the tabs.
  await page.locator('main').evaluate((m) => m.scrollTo(0, m.scrollHeight))
  await expect.poll(async () => (await usage.boundingBox())!.y).toBeLessThan(160)
  const after = (await usage.boundingBox())!
  expect(after.y + after.height).toBeGreaterThan(200)
  await page.screenshot({ path: 'e2e/screenshots/device-detail-scrolled-1440.png' })
})
