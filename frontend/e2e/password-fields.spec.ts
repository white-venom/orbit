// Every password and secret field has an eye button (user request 2026-10-05): sign-in, first sign-in, Settings,
// Staff (add, reset), "Confirm it's you", Add firewall and Add device (SNMP). The check fails for any
// input[type=password] on screen without its button. The value hides again after a submit and when a dialog closes,
// and no saved secret comes back from the API, so the eye can only show what was typed.
// (Settings' "turn 2-step verification off" form only shows with 2FA on: src/pages/password-fields.test.tsx.)
import { expect, test, type Locator, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, settle, watchPage } from './helpers'

const suffix = Date.now().toString().slice(-6)
const STAFF = { username: `e2e.eye${suffix}`, fullName: 'Eye Check', temp: 'eye-temp-pass-11' }

type Word = 'password' | 'secret'

/** Every input[type=password] on screen: is its eye button right after it, and what does it say? */
async function eyeReport(page: Page) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll<HTMLInputElement>('input[type="password"]')).map((el) => {
      const b = el.nextElementSibling
      const label = b instanceof HTMLButtonElement ? (b.getAttribute('aria-label') ?? '') : ''
      const ok =
        b instanceof HTMLButtonElement &&
        b.type === 'button' &&
        /^Show (password|secret)$/.test(label) &&
        b.getAttribute('aria-pressed') === 'false' &&
        b.getBoundingClientRect().width >= 44
      return { field: el.labels?.[0]?.textContent?.trim() || el.id, ok, button: label }
    }),
  )
}

async function expectEveryFieldHasEye(page: Page, where: string, expected: Record<string, Word>) {
  const report = await eyeReport(page)
  expect(report.filter((r) => !r.ok).map((r) => r.field), `${where}: password fields without an eye button`).toEqual([])
  const got = Object.fromEntries(report.map((r) => [r.field, r.button]))
  const want = Object.fromEntries(Object.entries(expected).map(([f, w]) => [f, `Show ${w}`]))
  expect(got, `${where}: password fields and their buttons`).toEqual(want)
}

/** Shows the value, checks the button's state, hides it again. */
async function expectToggle(field: Locator, word: Word) {
  const eye = field.locator('xpath=following-sibling::button[1]')
  await expect(eye).toHaveAttribute('aria-label', `Show ${word}`)
  await eye.click()
  await expect(field).toHaveAttribute('type', 'text')
  await expect(eye).toHaveAttribute('aria-label', `Hide ${word}`)
  await expect(eye).toHaveAttribute('aria-pressed', 'true')
  await eye.click()
  await expect(field).toHaveAttribute('type', 'password')
}

async function show(field: Locator, word: Word) {
  await field.locator('xpath=following-sibling::button[1]').click()
  await expect(field).toHaveAttribute('type', 'text')
  await expect(field.locator('xpath=following-sibling::button[1]')).toHaveAttribute('aria-label', `Hide ${word}`)
}

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** Keys that would hold a secret, anywhere in a JSON answer, with their (non-boolean) values. */
function secretValues(value: unknown, path = ''): string[] {
  if (Array.isArray(value)) return value.flatMap((v, i) => secretValues(v, `${path}[${i}]`))
  if (value && typeof value === 'object')
    return Object.entries(value as Record<string, unknown>).flatMap(([k, v]) => {
      const here = `${path}.${k}`
      const secretKey = /token|secret|passphrase|community|password|psk/i.test(k)
      if (secretKey && v !== null && typeof v !== 'boolean') return [`${here}=${JSON.stringify(v)}`]
      return secretValues(v, here)
    })
  return []
}

test.describe.configure({ mode: 'serial' })

test.describe('every password field has an eye button', () => {
  test('sign-in page', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await expectEveryFieldHasEye(page, 'sign-in', { Password: 'password' })
    await expectToggle(page.getByLabel('Password', { exact: true }), 'password')
    watch.expectClean()
  })

  test('first sign-in: set a new password', async ({ page }) => {
    await apiLogin(page)
    const created = await page.request.post('/api/users', {
      data: {
        username: STAFF.username,
        full_name: STAFF.fullName,
        designation: 'Support',
        role: 'staff',
        password: STAFF.temp,
        permissions: ['devices.view'],
        scope: { all: true, branch_ids: [], room_ids: [] },
      },
    })
    expect(created.status(), await created.text()).toBe(201)
    await page.context().clearCookies()
    await apiLogin(page, STAFF.username, STAFF.temp)

    const watch = watchPage(page)
    await page.goto('/')
    await expect(page.getByRole('heading', { level: 1, name: 'Set a new password' })).toBeVisible()
    await expectEveryFieldHasEye(page, 'set a new password', {
      'Temporary password': 'password',
      'New password': 'password',
      'Confirm new password': 'password',
    })
    const next = page.getByLabel('New password', { exact: true })
    await expectToggle(next, 'password')
    // Shown, then the form is sent (too short: refused before the server): hidden again.
    await next.fill('short')
    await show(next, 'password')
    await page.getByRole('button', { name: 'Save and continue' }).click()
    await expect(page.getByText('At least 10 characters')).toBeVisible()
    await expect(next).toHaveAttribute('type', 'password')
    watch.expectClean()
  })

  test('Settings: change password', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/settings?open=password')
    await settle(page)
    await expectEveryFieldHasEye(page, 'settings', {
      'Current password': 'password',
      'New password': 'password',
      'Confirm new password': 'password',
    })
    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Change password' }) })
    const current = card.getByLabel('Current password')
    await expectToggle(current, 'password')
    await current.fill('anything-1')
    await show(current, 'password')
    await card.locator('form').getByRole('button', { name: 'Change password' }).click() // the new one is empty: refused here
    await expect(card.getByText('At least 10 characters')).toBeVisible()
    await expect(current).toHaveAttribute('type', 'password')
    watch.expectClean()
  })

  test('Staff: add staff and reset password dialogs', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.goto('/admin/staff')
    await settle(page)

    await page.getByRole('button', { name: 'Add staff' }).click()
    const add = page.getByRole('dialog', { name: 'Add staff' })
    await expect(add).toBeVisible()
    await expectEveryFieldHasEye(page, 'add staff', { 'Temporary password': 'password' })
    const temp = add.getByLabel('Temporary password')
    await expectToggle(temp, 'password')
    await temp.fill('temp-pass-123')
    await show(temp, 'password')
    await add.getByRole('button', { name: 'Create account' }).click() // no name yet: refused here
    await expect(add.getByText('Name is required')).toBeVisible()
    await expect(temp).toHaveAttribute('type', 'password')
    await add.getByRole('button', { name: 'Cancel' }).click()
    await expect(add).toBeHidden()

    const openReset = async () => {
      await page.getByRole('button', { name: `Reset password for ${STAFF.username}` }).click()
      const d = page.getByRole('dialog', { name: `Reset password for ${STAFF.fullName}?` })
      await expect(d).toBeVisible()
      return d
    }
    let reset = await openReset()
    await expectEveryFieldHasEye(page, 'reset password', {
      'New password': 'password',
      'Confirm new password': 'password',
      'Your password': 'password',
    })
    await bothThemes(page, 'reset password dialog')
    await expectToggle(reset.getByLabel('Your password'), 'password')
    // Closing the dialog hides it: shown, Cancel, open again.
    await reset.getByLabel('New password', { exact: true }).fill('new-pass-12345')
    await show(reset.getByLabel('New password', { exact: true }), 'password')
    await reset.getByRole('button', { name: 'Cancel' }).click()
    await expect(reset).toBeHidden()
    reset = await openReset()
    await expect(reset.getByLabel('New password', { exact: true })).toHaveAttribute('type', 'password')
    // The footer button (outside the form) hides it too.
    await reset.getByLabel('Your password').fill('anything-1')
    await show(reset.getByLabel('Your password'), 'password')
    await reset.getByRole('button', { name: 'Reset password' }).click() // the new one is empty: refused here
    await expect(reset.getByText('At least 10 characters')).toBeVisible()
    await expect(reset.getByLabel('Your password')).toHaveAttribute('type', 'password')
    watch.expectClean()
  })

  test('"Confirm it\'s you" dialog', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/auth\/options$/, 403) // each save answers step_up_required (cancelled, nothing changes)
    await apiLogin(page)
    await page.goto('/settings?open=signin,password')
    await settle(page)
    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Sign-in', exact: true }) })
    await card.getByRole('checkbox', { name: /Offer "Remember me on this computer"/ }).click()

    const step = page.getByRole('dialog', { name: "Confirm it's you" })
    await card.getByRole('button', { name: 'Save' }).click()
    await expect(step).toBeVisible()
    // The dialog opens over Settings, whose change-password fields count too.
    await expectEveryFieldHasEye(page, "confirm it's you", {
      'Your password': 'password',
      'Current password': 'password',
      'New password': 'password',
      'Confirm new password': 'password',
    })
    const pw = step.getByLabel('Your password')
    await expectToggle(pw, 'password')
    await pw.fill('anything-1')
    await show(pw, 'password')
    await step.getByRole('button', { name: 'Cancel' }).click()
    await expect(step).toBeHidden()

    // Opened again: starts hidden and empty.
    await card.getByRole('button', { name: 'Save' }).click()
    await expect(step).toBeVisible()
    await expect(step.getByLabel('Your password')).toHaveAttribute('type', 'password')
    await expect(step.getByLabel('Your password')).toHaveValue('')
    await step.getByRole('button', { name: 'Cancel' }).click()
    await expect(step).toBeHidden()
    expect((await (await page.request.get('/api/auth/options')).json()).allow_remember).toBe(true)
    watch.expectClean()
  })

  test('Add firewall: SNMP and API secrets; no saved secret comes back', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.goto('/firewalls')
    await settle(page)
    await page.getByRole('button', { name: 'Add firewall' }).click()
    const add = page.getByRole('dialog', { name: 'Add firewall' })
    await expect(add).toBeVisible()
    await expectEveryFieldHasEye(page, 'add firewall', {
      'Auth password': 'secret',
      'Privacy password': 'secret',
      'API token': 'secret',
    })
    await bothThemes(page, 'add firewall dialog')
    await expectToggle(add.getByLabel('Auth password'), 'secret')
    const token = add.getByLabel('API token')
    await token.fill('fgt-token-123')
    await show(token, 'secret')
    await add.getByRole('button', { name: 'Add firewall' }).click() // no name yet: refused here
    await expect(add.getByText('Name is required')).toBeVisible()
    await expect(token).toHaveAttribute('type', 'password')
    await add.getByRole('button', { name: 'Cancel' }).click()

    // Saved secrets are never sent back: the edit form can only start empty.
    const list = await (await page.request.get('/api/firewalls')).json()
    expect(secretValues(list), 'secret values in GET /api/firewalls').toEqual([])
    watch.expectClean()
  })

  test('Add device: SNMP community and SNMPv3 passwords', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/devices')
    await settle(page)
    await page.getByRole('button', { name: 'Add device' }).click()
    const dialog = page.getByRole('dialog', { name: 'Add device' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('Type').selectOption('switch')
    await expectEveryFieldHasEye(page, 'add device v2c', { Community: 'secret' })
    await expectToggle(dialog.getByLabel('Community'), 'secret')
    await dialog.getByLabel('SNMP version').selectOption('3')
    await expectEveryFieldHasEye(page, 'add device v3', { 'Auth password': 'secret', 'Privacy password': 'secret' })
    await expectToggle(dialog.getByLabel('Privacy password'), 'secret')
    watch.expectClean()
  })
})

test.afterAll(async ({ playwright }, testInfo) => {
  // Remove the staff account this spec made (retire = deactivate) so the staff list stays as other specs expect.
  const api = await playwright.request.newContext({ baseURL: testInfo.project.use.baseURL })
  await api.post('/api/auth/login', { data: { username: ADMIN.username, password: ADMIN.password } })
  const users = await (await api.get('/api/users')).json()
  const me = (users.items as { id: number; username: string }[]).find((u) => u.username === STAFF.username)
  if (me) await api.patch(`/api/users/${me.id}`, { data: { is_active: false } })
  await api.dispose()
})
