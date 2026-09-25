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
