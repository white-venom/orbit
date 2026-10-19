// Map (request 129): the diagram draws every branch, room and device; hover shows details; a click opens the device;
// search and "Problems only" fade the rest; zoom. axe in light and dark, 375 px, English only.
import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

test('map: branches, rooms and devices as one diagram', async ({ page }) => {
  const watch = watchPage(page)
  await apiLogin(page)
  await page.goto('/map')
  await settle(page)
  await expect(page.getByRole('heading', { name: 'Map', level: 1 })).toBeVisible()
  const map = page.getByRole('group', { name: 'Device map: branches, rooms and devices' })
  await expect(map).toBeVisible()
  const tiles = map.getByRole('link')
  const data = await (await page.request.get('/api/map')).json()
  const total = data.branches.reduce((s: number, b: { rooms: { devices: unknown[] }[] }) => s + b.rooms.reduce((t, r) => t + r.devices.length, 0), 0) + data.unplaced.length
  await expect(tiles).toHaveCount(total)
  await expect(page.getByRole('list', { name: 'Legend' })).toContainText('Online, monitoring agent missing')

  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await screenshot(page, `map-1440-${theme}`)
    await expectA11y(page, `map (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))

  // Hover: the details; a click opens the device.
  const first = tiles.first()
  await first.hover()
  const tip = page.getByRole('tooltip')
  await expect(tip).toBeVisible()
  await screenshot(page, 'map-hover')

  // Search fades the rest and says how many it found.
  const name = data.branches[0].rooms.find((r: { devices: unknown[] }) => r.devices.length)?.devices[0].name as string
  await page.getByLabel('Find a PC, user or IP').fill(name)
  await expect(page.getByRole('status').filter({ hasText: 'found' })).toBeVisible()
  await page.getByLabel('Find a PC, user or IP').fill('')

  await page.getByRole('button', { name: 'Zoom in' }).click()
  await page.getByRole('button', { name: 'Fit' }).click()

  await first.click()
  await expect(page).toHaveURL(/\/devices\/\d+$/)

  await page.setViewportSize({ width: 375, height: 800 })
  await page.goto('/map')
  await settle(page)
  await expectNoOverflow(page, 'map 375')
  await screenshot(page, 'map-375-light')
  await expectEnglishOnly(page, 'map')
  watch.expectClean()
})
