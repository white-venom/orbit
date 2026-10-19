// Install / update PC Helper (request 100): the PCs a bulk update covers, picking PCs, and Install by IP.
// axe in light and dark, 375 px, English only.
import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle } from './helpers'

test('install / update PC Helper on many PCs', async ({ page }) => {
  await apiLogin(page)
  await page.goto('/admin/pc-helper')
  await settle(page)
  await expect(page.getByRole('heading', { name: 'Install / update PC Helper', level: 1 })).toBeVisible()
  await expect(page.getByLabel('Which PCs')).toHaveValue('outdated')
  await expect(page.getByText(/PCs? will get|No PC to update/).first()).toBeVisible()
  await page.getByLabel('Which PCs').selectOption('picked')
  await expect(page.getByRole('group', { name: 'PCs' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Install on PCs by IP…' })).toBeVisible()
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await screenshot(page, `pc-helper-1440-${theme}`)
    await expectA11y(page, `pc helper (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
  await page.setViewportSize({ width: 375, height: 800 })
  await expectNoOverflow(page, 'pc helper 375')
  await expectEnglishOnly(page, 'pc helper')
})
