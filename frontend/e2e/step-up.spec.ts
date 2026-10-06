// "Confirm it's you" (step-up): changing another super admin opens one password dialog from any page, a wrong
// password shows an error, the right one saves the change (the request is sent again by itself), Cancel leaves it
// unsaved with a clear message, and a super admin with 2FA can use a code instead. axe light + dark, 375 px.
import { createHmac } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const suffix = Date.now().toString().slice(-6)
const BOSS = {
  username: `e2e.boss${suffix}`,
  fullName: 'Second Boss',
  temp: 'boss-temp-pass-11',
  password: 'boss-own-pass-222',
}

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** Drop this browser's step-up grant, so the next sensitive action has to ask. */
async function dropGrant(page: Page) {
  await page.context().clearCookies({ name: 'orbit_stepup' })
}

/** RFC 6238 code (SHA-1, 6 digits, 30 s) for `step` steps from now. */
function totp(secretBase32: string, step = 0): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  let bits = ''
  for (const ch of secretBase32.replace(/=+$/, '').toUpperCase()) bits += alphabet.indexOf(ch).toString(2).padStart(5, '0')
  const key = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)))
  const counter = Math.floor(Date.now() / 1000 / 30) + step
  const msg = Buffer.alloc(8)
  msg.writeBigUInt64BE(BigInt(counter))
  const h = createHmac('sha1', key).update(msg).digest()
  const off = h[h.length - 1] & 0xf
  const n = ((h[off] & 0x7f) << 24) | (h[off + 1] << 16) | (h[off + 2] << 8) | h[off + 3]
  return String(n % 1_000_000).padStart(6, '0')
}

async function bossRow(page: Page) {
  return page.getByRole('table', { name: 'Staff' }).locator('tbody tr', { hasText: BOSS.username })
}

test.describe.configure({ mode: 'serial' })

test.describe('confirm it is you', () => {
  test.beforeAll(async ({ browser }) => {
    // A second super admin (created with a grant, through the API) who has set their own password.
    const page = await browser.newPage()
    await apiLogin(page)
    expect((await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })).status()).toBe(200)
    const created = await page.request.post('/api/users', {
      data: {
        username: BOSS.username,
        full_name: BOSS.fullName,
        designation: 'Director',
        role: 'super_admin',
        password: BOSS.temp,
        permissions: [],
        scope: { all: true, branch_ids: [], room_ids: [] },
      },
    })
    expect(created.status(), await created.text()).toBe(201)
    await page.request.post('/api/auth/logout')
    await apiLogin(page, BOSS.username, BOSS.temp)
    const changed = await page.request.post('/api/auth/change-password', {
      data: { current_password: BOSS.temp, new_password: BOSS.password },
    })
    expect(changed.status()).toBe(204)
    await page.close()
  })

  test('editing the other super admin: wrong password, then the right one saves it', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/users\/\d+$/, 403) // the first save answers step_up_required
    watch.allow(/^\/api\/auth\/step-up$/, 400) // the wrong password
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await dropGrant(page)
    await page.goto('/admin/staff')
    await settle(page)

    await (await bossRow(page)).locator('td').first().click()
    const edit = page.getByRole('dialog', { name: `Edit ${BOSS.fullName}` })
    await expect(edit).toBeVisible()
    await expect(edit.getByText('Saving changes to a super admin account asks for your password first.')).toBeVisible()
    await edit.getByLabel('Designation').fill('Head of Accounts')
    await edit.getByRole('button', { name: 'Save changes' }).click()

    const step = page.getByRole('dialog', { name: "Confirm it's you" })
    await expect(step).toBeVisible()
    await expect(step.getByLabel('Your password')).toBeFocused()
    await expect(step.getByRole('button', { name: 'Use a 2FA code instead' })).toHaveCount(0) // 2FA is off for admin
    await bothThemes(page, 'confirm dialog')
    await expectEnglishOnly(page, 'confirm dialog')
    await screenshot(page, 'step-up-1440-light')

    // Empty, then wrong: the dialog stays open with a clear error.
    await step.getByRole('button', { name: 'Confirm' }).click()
    await expect(step.getByText('Enter your password')).toBeVisible()
    await step.getByLabel('Your password').fill('not-my-password-1')
    await step.getByRole('button', { name: 'Confirm' }).click()
    await expect(step.getByRole('alert')).toHaveText('Your password is wrong.')
    await expect(step.getByLabel('Your password')).toHaveValue('')

    // The right one: confirmed, and the save goes through by itself.
    await step.getByLabel('Your password').fill(ADMIN.password)
    await step.getByLabel('Your password').press('Enter')
    await expect(page.getByRole('status').filter({ hasText: `${BOSS.fullName} updated` })).toBeVisible()
    await expect(step).toBeHidden()
    await expect(edit).toBeHidden()
    await expect(await bossRow(page)).toContainText('Head of Accounts')

    // Within 5 minutes the next change doesn't ask again.
    await (await bossRow(page)).locator('td').first().click()
    await edit.getByLabel('Designation').fill('Director')
    await edit.getByRole('button', { name: 'Save changes' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${BOSS.fullName} updated` }).first()).toBeVisible()
    await expect(step).toHaveCount(0)

    // The other super admin sees it on the Overview; the audit log has both tries.
    const overview = await (await page.request.get('/api/overview')).json()
    const titles = (overview.recent_events as { kind: string; title: string }[])
      .filter((e) => e.kind === 'admin_account_changed')
      .map((e) => e.title)
    expect(titles).toContain(`Super admin admin changed ${BOSS.username}: designation`)
    for (const action of ['auth.step_up_denied', 'auth.step_up']) {
      const audit = await (await page.request.get('/api/audit', { params: { action } })).json()
      expect(audit.total, action).toBeGreaterThan(0)
    }
    watch.expectClean()
  })

  test('cancel leaves it unsaved and says why; the dialog fits 375 px', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/users\/\d+$/, 403)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await apiLogin(page)
    await dropGrant(page)
    await page.goto('/admin/staff')
    await settle(page)

    await (await bossRow(page)).locator('td').first().click()
    const edit = page.getByRole('dialog', { name: `Edit ${BOSS.fullName}` })
    await edit.getByLabel('Designation').fill('Should not be saved')
    await edit.getByRole('button', { name: 'Save changes' }).click()
    const step = page.getByRole('dialog', { name: "Confirm it's you" })
    await expect(step).toBeVisible()
    await expectNoOverflow(page, 'confirm dialog 375px')
    const box = await step.boundingBox()
    expect(box && box.x >= 0 && box.x + box.width <= 375, 'dialog inside the screen').toBe(true)
    await bothThemes(page, 'confirm dialog 375px')
    await screenshot(page, 'step-up-375-light')

    await step.getByRole('button', { name: 'Cancel' }).click()
    await expect(step).toBeHidden()
    await expect(edit.getByRole('alert')).toHaveText('Not saved. Changes to a super admin account need your password.')
    const users = await (await page.request.get('/api/users')).json()
    const boss = (users.items as { username: string; designation: string }[]).find((u) => u.username === BOSS.username)
    expect(boss?.designation).toBe('Director')
    watch.expectClean()
  })

  test('a super admin with 2FA can confirm with a code', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/users\/\d+$/, 403)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    // The second super admin turns 2FA on and signs in with a code.
    await apiLogin(page, BOSS.username, BOSS.password)
    const setup = await (await page.request.post('/api/auth/totp/setup')).json()
    expect((await page.request.post('/api/auth/totp/enable', { data: { code: totp(setup.secret) } })).status()).toBe(204)
    const login = await page.request.post('/api/auth/login', {
      data: { username: BOSS.username, password: BOSS.password, totp_code: totp(setup.secret) },
    })
    expect(login.status()).toBe(200)
    const users = (await (await page.request.get('/api/users')).json()).items as { id: number; username: string; full_name: string; designation: string }[]
    const admin = users.find((u) => u.username === ADMIN.username)!
    const before = admin.designation

    await page.goto('/admin/staff')
    await settle(page)
    const adminRow = page
      .getByRole('table', { name: 'Staff' })
      .locator('tbody tr')
      .filter({ has: page.getByText(ADMIN.username, { exact: true }) })
    await adminRow.locator('td').first().click()
    const edit = page.getByRole('dialog', { name: `Edit ${admin.full_name}` })
    await edit.getByLabel('Designation').fill('Owner')
    await edit.getByRole('button', { name: 'Save changes' }).click()
    const step = page.getByRole('dialog', { name: "Confirm it's you" })
    await expect(step).toBeVisible()
    // With 2-step verification on, "Confirm it's you" takes only a code (security review C16): no password, no switch.
    await expect(step.getByLabel('6-digit code')).toBeFocused()
    await expect(step.getByRole('button', { name: 'Use your password instead' })).toHaveCount(0)
    await bothThemes(page, 'confirm dialog with a 2FA code')
    // The sign-in used this 30-second code; the next one is accepted too (one step ahead) and is still unused.
    await step.getByLabel('6-digit code').fill(totp(setup.secret, 1))
    await step.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'updated' })).toBeVisible()
    await expect(step).toBeHidden()

    // Put it back (the grant is still valid) and turn 2FA off again.
    expect((await page.request.patch(`/api/users/${admin.id}`, { data: { designation: before } })).status()).toBe(200)
    // Turning 2FA off needs the password and a fresh code (C16). This step's codes are used up: wait for the next one.
    await page.waitForTimeout(30_000 - (Date.now() % 30_000) + 1_000)
    const off = await page.request.post('/api/auth/totp/disable', { data: { password: BOSS.password, code: totp(setup.secret, 1) } })
    expect(off.status()).toBe(204)
    watch.expectClean()
  })
})
