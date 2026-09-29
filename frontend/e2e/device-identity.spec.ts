// Device page: "Two agents claim to be <PC>" (security review D1). The claim is added to the real device detail with
// page.route (claims only come from the Zabbix sync); the decision goes through "confirm it's you" for real.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

const now = () => new Date().toISOString()

test('an identity alert shows the facts and the decision asks for the password', async ({ page }) => {
  const watch = watchPage(page)
  watch.allow(/^\/api\/devices\/\d+\/identity$/, 403)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await apiLogin(page)
  const list = await (await page.request.get('/api/devices', { params: { q: 'BR1-R1-PC01' } })).json()
  const id = (list.items as { id: number; hostname: string }[]).find((d) => d.hostname === 'BR1-R1-PC01')!.id
  const claim = {
    id: 91,
    kind: 'zabbix_host',
    severity: 'critical',
    host_id: '10999',
    host_name: 'EVIL-PC',
    bound_host_id: '10102',
    bound_host_name: 'BR1-R1-PC01',
    ips: ['192.168.5.66', '192.168.72.66'],
    agent_version: '0.2.1',
    mesh_node_id: 'node//AbCdEfGhIjKlMnOpQrStUvWxYz0123456789',
    current_mesh_node_id: 'node//real-node-id-of-this-pc-000000',
    first_seen_at: now(),
    last_seen_at: now(),
  }
  let open = true
  let posts = 0
  let body: unknown = null
  await page.route(`**/api/devices/${id}`, async (route) => {
    const res = await route.fetch()
    const json = await res.json()
    await route.fulfill({ response: res, json: { ...json, identity_claims: open ? [claim] : [] } })
  })
  // The first decision gets 403 step_up_required (as the server would without a fresh confirmation).
  await page.route(`**/api/devices/${id}/identity`, async (route) => {
    posts++
    body = route.request().postDataJSON()
    if (posts === 1) {
      await route.fulfill({ status: 403, json: { detail: "Confirm it's you: enter your password", code: 'step_up_required' } })
      return
    }
    open = false
    const detail = await (await page.request.get(`/api/devices/${id}`)).json()
    await route.fulfill({ json: { ...detail, identity_claims: [] } })
  })

  await page.goto(`/devices/${id}`)
  await settle(page)
  const card = page.getByRole('region', { name: 'Two agents claim to be BR1-R1-PC01' })
  await expect(card).toBeVisible()
  await expect(card).toContainText('EVIL-PC')
  await expect(card).toContainText('192.168.5.66')
  await expect(card).toContainText('Critical')
  await bothThemes(page, 'identity alert')
  await expectEnglishOnly(page, 'identity alert')
  await screenshot(page, 'identity-alert-1440-light')

  await page.setViewportSize({ width: 375, height: 812 })
  await settle(page)
  await expect(card).toBeVisible()
  await expectNoOverflow(page, 'identity alert 375px')
  await expectA11y(page, 'identity alert 375px')
  await screenshot(page, 'identity-alert-375-light')
  await page.setViewportSize({ width: 1440, height: 900 })

  await card.getByRole('button', { name: 'Keep current' }).click()
  const ask = page.getByRole('dialog', { name: 'Ignore EVIL-PC for BR1-R1-PC01?' })
  await expect(ask).toBeVisible()
  await ask.getByRole('button', { name: 'Keep current' }).click()
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await step.getByLabel('Your password').fill(ADMIN.password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Saved your decision for BR1-R1-PC01' })).toBeVisible()
  await expect(card).toHaveCount(0)
  expect(posts).toBe(2)
  expect(body).toEqual({ action: 'keep', claim_id: 91 })
  watch.expectClean()
})
