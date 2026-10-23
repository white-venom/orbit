// The sign-in page: "Remember me on this computer" (sent with the sign-in; only a ticked sign-in gets a persistent
// cookie), the eye button in the password field (type, aria, keyboard, 44 px hit area, hidden again after a failed
// sign-in), the 375 px layout with axe in light and dark, and Settings → Sign-in turning the box off.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, uiLogin, watchPage } from './helpers'

// The server's defaults: 7 days at most, and 3 days without use (auth.remember_idle_days).
const HINT = "Stay signed in for 7 days (or until it is not used for 3 days). Don't tick this on a shared PC."

const rememberBox = (page: Page) => page.getByRole('checkbox', { name: /Remember me on this computer/ })
const passwordField = (page: Page) => page.getByLabel('Password', { exact: true })

async function sessionCookie(page: Page) {
  return (await page.context().cookies()).find((c) => c.name === 'orbit_session')
}

function loginRequest(page: Page) {
  return page.waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === '/api/auth/login')
}

// Call after page.emulateMedia({ reducedMotion: 'reduce' }): otherwise axe reads the colours halfway through the
// fields' 120 ms colour transition after the theme switch.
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

test.describe('remember me and show password', () => {
  // The last test turns the option off; put it back even when that test fails half-way.
  test.afterAll(async ({ playwright }, testInfo) => {
    const api = await playwright.request.newContext({ baseURL: testInfo.project.use.baseURL })
    await api.post('/api/auth/login', { data: { username: ADMIN.username, password: ADMIN.password } })
    await api.post('/api/auth/step-up', { data: { password: ADMIN.password } })
    await api.patch('/api/auth/options', { data: { allow_remember: true } })
    await api.dispose()
  })

  test('a ticked box is sent with the sign-in and gives a 7-day cookie', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    const box = rememberBox(page)
    await expect(box).toBeVisible()
    await expect(page.getByText(HINT)).toBeVisible()
    await expect(box).not.toBeChecked()
    await box.click()
    await expect(box).toBeChecked()

    await page.getByLabel('Username').fill(ADMIN.username)
    await passwordField(page).fill(ADMIN.password)
    const sent = loginRequest(page)
    await page.getByRole('button', { name: 'Sign in' }).click()
    expect((await sent).postDataJSON()).toMatchObject({ username: ADMIN.username, remember: true })
    await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()

    const cookie = await sessionCookie(page)
    expect(cookie, 'session cookie').toBeTruthy()
    expect(cookie!.expires).toBeGreaterThan(Date.now() / 1000 + 6.9 * 86400)
    expect(cookie!.expires).toBeLessThan(Date.now() / 1000 + 7.1 * 86400)
    expect(cookie!.httpOnly).toBe(true)
    expect(cookie!.sameSite).toBe('Strict')
    watch.expectClean()
  })

  test('an unticked sign-in gets a cookie that ends with the browser', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await expect(rememberBox(page)).toBeVisible()
    const sent = loginRequest(page)
    await uiLogin(page)
    expect((await sent).postDataJSON()).toMatchObject({ remember: false })
    await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()
    expect((await sessionCookie(page))?.expires).toBe(-1) // a browser-session cookie
    watch.expectClean()
  })

  test('the eye button shows and hides the password and hides it again after a failed sign-in', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/auth\/login$/, 401)
    await page.goto('/')
    await expect(rememberBox(page)).toBeVisible()
    const field = passwordField(page)
    const eye = page.getByRole('button', { name: 'Show password' })
    await expect(field).toHaveAttribute('type', 'password')
    await expect(field).toHaveAttribute('autocomplete', 'current-password')
    await expect(eye).toHaveAttribute('type', 'button')
    await expect(eye).toHaveAttribute('aria-pressed', 'false')

    // The hit area is 44 px tall although the field is 32 px: 5 px above and below the field still hit the button.
    const f = (await field.boundingBox())!
    const e = (await eye.boundingBox())!
    expect(e.width).toBeGreaterThanOrEqual(44)
    expect(e.x + e.width).toBeLessThanOrEqual(f.x + f.width + 0.5) // inside the field
    const hits = await page.evaluate(
      ({ x, top, bottom }) =>
        [top - 5, bottom + 5].map((y) => document.elementFromPoint(x, y)?.closest('button')?.getAttribute('aria-label') ?? null),
      { x: e.x + e.width / 2, top: f.y, bottom: f.y + f.height },
    )
    expect(hits).toEqual(['Show password', 'Show password'])

    // Keyboard: Tab from the field reaches the button, Space shows the password, and nothing is sent.
    await page.getByLabel('Username').fill(ADMIN.username)
    await field.fill('not-the-password')
    await field.focus()
    await page.keyboard.press('Tab')
    await expect(eye).toBeFocused()
    let posted = false
    page.on('request', (r) => {
      if (new URL(r.url()).pathname === '/api/auth/login') posted = true
    })
    await page.keyboard.press('Space')
    await expect(field).toHaveAttribute('type', 'text')
    await expect(field).toHaveValue('not-the-password')
    await expect(field).toHaveAttribute('autocomplete', 'current-password')
    const hide = page.getByRole('button', { name: 'Hide password' })
    await expect(hide).toHaveAttribute('aria-pressed', 'true')
    await page.keyboard.press('Enter') // the button is not a submit button either
    await expect(field).toHaveAttribute('type', 'password')
    expect(posted).toBe(false)

    // Shown, then a wrong password: hidden again.
    await page.getByRole('button', { name: 'Show password' }).click()
    await expect(field).toHaveAttribute('type', 'text')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toHaveText('Wrong username or password.')
    await expect(field).toHaveAttribute('type', 'password')
    await expect(page.getByRole('button', { name: 'Show password' })).toHaveAttribute('aria-pressed', 'false')
    watch.expectClean()
  })

  test('375 px: the field, the eye and the box fit; axe in light and dark', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await page.goto('/')
    await expect(rememberBox(page)).toBeVisible()
    await passwordField(page).fill('example-pass')
    await expectNoOverflow(page, 'sign-in 375px')
    const f = (await passwordField(page).boundingBox())!
    expect(f.x).toBeGreaterThanOrEqual(15) // 16 px side gutter
    expect(f.x + f.width).toBeLessThanOrEqual(375 - 15)
    const e = (await page.getByRole('button', { name: 'Show password' }).boundingBox())!
    expect(e.x + e.width).toBeLessThanOrEqual(f.x + f.width + 0.5)
    const hint = (await page.getByText(HINT).boundingBox())!
    expect(hint.x + hint.width).toBeLessThanOrEqual(375 - 15)
    await bothThemes(page, 'sign-in 375px')
    await expectEnglishOnly(page, 'sign-in 375px')
    await screenshot(page, 'sign-in-remember-375-light')
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'))
    await page.getByRole('button', { name: 'Show password' }).click()
    await screenshot(page, 'sign-in-remember-375-dark-shown')
    watch.expectClean()
  })

  test('a super admin turns the box off in Settings; the sign-in page hides it and the server ignores it', async ({
    page,
    browser,
  }, testInfo) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/auth\/options$/, 403) // the first save answers step_up_required
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page) // not remembered: turning the option off keeps this browser signed in
    await page.context().clearCookies({ name: 'orbit_stepup' })
    await page.goto('/settings?open=signin')
    await settle(page)

    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Sign-in', exact: true }) })
    const allow = card.getByRole('checkbox', { name: /Offer "Remember me on this computer" on the sign-in page/ })
    await expect(allow).toBeChecked()
    await expect(card.getByText(/^Ticked, the browser stays signed in for 7 days, or until it is not used for 3 days\./)).toBeVisible()
    const save = card.getByRole('button', { name: 'Save' })
    await expect(save).toBeDisabled()
    await allow.click()
    await expect(card.getByText('Remembered sign-ins end')).toBeVisible()
    await bothThemes(page, 'settings sign-in')
    await expectEnglishOnly(page, 'settings sign-in')
    await screenshot(page, 'settings-sign-in-off-light')
    await save.click()
    await confirmItsMe(page, ADMIN.password)
    await expect(page.getByRole('status').filter({ hasText: 'Sign-in settings saved' })).toBeVisible()
    expect((await (await page.request.get('/api/auth/options')).json()).allow_remember).toBe(false)
    await expect(page.getByRole('heading', { level: 1, name: 'Settings' })).toBeVisible() // still signed in
    await expect(allow).not.toBeChecked()

    // Another browser: no box on the sign-in page, and remember=true sent anyway gets a browser-session cookie.
    const other = await browser.newContext({ baseURL: testInfo.project.use.baseURL })
    const fresh = await other.newPage()
    const options = fresh.waitForResponse((r) => new URL(r.url()).pathname === '/api/auth/options')
    await fresh.goto('/')
    expect((await (await options).json()).allow_remember).toBe(false)
    await expect(fresh.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await expect(rememberBox(fresh)).toHaveCount(0)
    const res = await fresh.request.post('/api/auth/login', { data: { ...ADMIN, remember: true } })
    expect(res.status()).toBe(200)
    expect((await other.cookies()).find((c) => c.name === 'orbit_session')?.expires).toBe(-1)
    await other.close()

    // On again for the other specs (this browser's grant is still valid).
    await allow.click()
    await save.click()
    await expect(page.getByRole('status').filter({ hasText: 'Sign-in settings saved' }).first()).toBeVisible()
    await expect.poll(async () => (await (await page.request.get('/api/auth/options')).json()).allow_remember).toBe(true)
    watch.expectClean()
  })
})
