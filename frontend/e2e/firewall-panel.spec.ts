// Firewalls → "IPs and ports" (request 53, demo data): interfaces with their admin access, port-forwards, rules
// with the ports they open. axe in light and dark, English only.
import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, screenshot, settle } from './helpers'

test('firewall IPs and ports panel', async ({ page }) => {
  await apiLogin(page)
  await page.goto('/firewalls')
  await settle(page)
  const button = page.getByRole('button', { name: /^IPs and ports of / }).first()
  await expect(button).toBeVisible()
  await button.click()
  const dlg = page.getByRole('dialog', { name: /^IPs and ports: / })
  await expect(dlg).toBeVisible()
  await expect(dlg.getByRole('heading', { name: /Interfaces and IPs/ })).toBeVisible()
  await expect(dlg.getByRole('heading', { name: /Port-forwards/ })).toBeVisible()
  await expect(dlg.getByRole('heading', { name: /Rules and the ports they open/ })).toBeVisible()
  await expect(dlg.getByText('HTTPS open from the internet')).toBeVisible()
  await expect(dlg.getByText('192.168.5.67:8444')).toBeVisible()
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await screenshot(page, `firewall-panel-${theme}`)
    await expectA11y(page, `firewall panel (${theme})`)
  }
  await expectEnglishOnly(page, 'firewall panel')
})
