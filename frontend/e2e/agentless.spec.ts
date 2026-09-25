import { expect, test } from '@playwright/test'
import { apiLogin } from './helpers'

test('agentless RDP-connected PCs show a badge, RDP history and the install hint', async ({ page }) => {
  await apiLogin(page)
  await page.goto('/devices?q=BR2-R2')
  const row = page.locator('tbody tr', { hasText: 'No agent · seen via RDP' }).first()
  await expect(row).toBeVisible()
  await row.click()

  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect(page.getByText('No agent · seen via RDP').first()).toBeVisible()
  await expect(page.getByText('Seen via RDP', { exact: true })).toBeVisible()
  await expect(page.getByText('Last client IP')).toBeVisible()
  await expect(page.getByText('Session history').first()).toBeVisible()
  await expect(page.getByText('No Orbit agent on this PC').first()).toBeVisible()
  // Status is never "Offline" for these PCs: Orbit can't know.
  await expect(page.getByRole('heading', { level: 1 }).locator('..').getByText('Offline')).toHaveCount(0)
  // Windows logon history needs the agent, so there is no Logins tab.
  await expect(page.getByRole('tab', { name: 'Logins' })).toHaveCount(0)
  await page.getByRole('tab', { name: /Software/ }).click()
  await expect(page.getByText('Install the Orbit agent on this PC to see hardware, software and screenshots.', { exact: false }).first()).toBeVisible()
})
