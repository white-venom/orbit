// Settings → Data kept (super admins): the days per kind with their limits, a warning before a value goes down, Save
// after "Confirm it's you", and nothing for staff (no card, 403 from the API). axe light + dark, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const suffix = Date.now().toString().slice(-6)
const STAFF = { username: `e2e.keep${suffix}`, temp: 'keep-temp-pass-11', password: 'keep-own-pass-222' }

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function confirmItsMe(page: Page, password: string) {
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await expect(step).toBeVisible()
  await step.getByLabel('Your password').fill(password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(step).toBeHidden()
}

test.describe.configure({ mode: 'serial' })

test.describe('data kept', () => {
  test('a super admin sees the days, is warned before lowering one and saves after confirming', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/settings\/retention$/, 403) // the first save answers step_up_required
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.context().clearCookies({ name: 'orbit_stepup' })
    await page.goto('/settings?open=retention')
    await settle(page)

    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Data kept' }) })
    await expect(card.getByLabel('Login history (days)')).toHaveValue('365')
    await expect(card.getByLabel('Audit log (days)')).toHaveValue('730')
    await expect(card.getByLabel('Control jobs (days)')).toHaveValue('180')
    await expect(card.getByText(/^Kept by their own rule: Sites per device \(firewall logs\) 90 days/)).toBeVisible()
    await expect(card.getByText(/^Not run yet\. The first clean-up starts tonight at about 01:30 IST\.$/)).toBeVisible()
    await bothThemes(page, 'data kept')
    await expectEnglishOnly(page, 'data kept')
    await screenshot(page, 'data-kept-light')

    // Out of range: the field says so and Save stays off.
    await card.getByLabel('Audit log (days)').fill('100')
    await expect(card.getByText('A whole number from 365 to 3650')).toBeVisible()
    await expect(card.getByRole('button', { name: 'Save' })).toBeDisabled()
    await card.getByLabel('Audit log (days)').fill('730')
    await expect(card.getByRole('button', { name: 'Save' })).toBeDisabled() // nothing changed

    // Lowering a value warns that older rows go tonight.
    await card.getByLabel('Login history (days)').fill('90')
    await expect(card.getByText('Older rows will be deleted')).toBeVisible()
    await card.getByRole('button', { name: 'Save' }).click()
    await confirmItsMe(page, ADMIN.password)
    await expect(page.getByRole('status').filter({ hasText: 'Data kept settings saved' })).toBeVisible()
    const saved = await (await page.request.get('/api/settings/retention')).json()
    expect(saved.kinds.find((k: { key: string }) => k.key === 'logons').days).toBe(90)
    await expect(card.getByLabel('Login history (days)')).toHaveValue('90')
    await expect(card.getByText('Older rows will be deleted')).toHaveCount(0)

    await page.setViewportSize({ width: 375, height: 812 })
    await page.reload()
    await settle(page)
    await expect(page.getByLabel('Login history (days)')).toHaveValue('90')
    await expectNoOverflow(page, 'data kept 375px')
    await bothThemes(page, 'data kept 375px')
    await card.getByLabel('Events (days)', { exact: true }).fill('60')
    await screenshot(page, 'data-kept-375-light') // with the warning
    await card.getByLabel('Events (days)', { exact: true }).fill('365')

    // Back to the default for the other specs (the grant is still valid).
    const reset = await page.request.patch('/api/settings/retention', { data: { days: { logons: 365 } } })
    expect(reset.status()).toBe(200)
    watch.expectClean()
  })

  test('staff get no card and no answer from the API', async ({ page }) => {
    await apiLogin(page)
    const created = await page.request.post('/api/users', {
      data: {
        username: STAFF.username,
        full_name: 'Keep Staff',
        designation: 'Support',
        role: 'staff',
        password: STAFF.temp,
        permissions: ['devices.view', 'audit.view'],
        scope: { all: true, branch_ids: [], room_ids: [] },
      },
    })
    expect(created.status(), await created.text()).toBe(201)
    await page.request.post('/api/auth/logout')
    await apiLogin(page, STAFF.username, STAFF.temp)
    const changed = await page.request.post('/api/auth/change-password', {
      data: { current_password: STAFF.temp, new_password: STAFF.password },
    })
    expect(changed.status()).toBe(204)
    await apiLogin(page, STAFF.username, STAFF.password)

    const watch = watchPage(page)
    await page.goto('/settings')
    await settle(page)
    await expect(page.getByRole('heading', { level: 1, name: 'Settings' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Data kept' })).toHaveCount(0)
    expect((await page.request.get('/api/settings/retention')).status()).toBe(403)
    expect((await page.request.patch('/api/settings/retention', { data: { days: { logons: 90 } } })).status()).toBe(403)
    watch.expectClean()
  })
})
