// Remote sessions (req 7, 16) in demo mode, where the fake MeshCentral answers with a guest link. A super admin gets
// desktop, view only, terminal and files; after "Confirm it's you" the link opens in a new tab and a panel shows until
// when it works, copies it and ends it. A staff user with only the "view only" right sees just "Desktop — view only".
// Settings → Remote control. axe light + dark, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const suffix = Date.now().toString().slice(-6)
const VIEWER = { username: `e2e.viewer${suffix}`, temp: 'viewer-temp-pass-11', password: 'viewer-own-pass-222' }

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** window.open is recorded instead: the demo link points at a MeshCentral that doesn't exist here. */
async function recordOpens(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { __opened: string[] }
    w.__opened = []
    window.open = ((url?: string | URL) => {
      w.__opened.push(String(url))
      return null
    }) as typeof window.open
  })
}

const opened = (page: Page) => page.evaluate(() => (window as unknown as { __opened: string[] }).__opened)

/** An approved head-office PC that is online in the demo (so MeshCentral's fake lists it online too). */
async function onlinePc(page: Page): Promise<{ id: number; hostname: string }> {
  const list = await (await page.request.get('/api/devices', { params: { q: 'HO-R1-PC', limit: 50 } })).json()
  const pc = (list.items as { id: number; hostname: string; online: string; type: string }[]).find(
    (d) => d.type === 'pc' && d.online === 'online',
  )
  expect(pc, 'an online demo PC').toBeTruthy()
  await expect
    .poll(async () => (await (await page.request.get(`/api/devices/${pc!.id}`)).json()).remote.mesh?.online, {
      timeout: 70_000,
      message: 'the demo MeshCentral sync lists the PC online',
    })
    .toBe(true)
  return pc!
}

async function confirmItsMe(page: Page, password: string) {
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await expect(step).toBeVisible()
  await step.getByLabel('Your password').fill(password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(step).toBeHidden()
}

test.describe.configure({ mode: 'serial' })

test.describe('remote sessions', () => {
  test.beforeAll(async ({ browser }) => {
    // A staff user with only "See a PC's screen (view only)", all branches.
    const page = await browser.newPage()
    await apiLogin(page)
    const created = await page.request.post('/api/users', {
      data: {
        username: VIEWER.username,
        full_name: 'View Only Staff',
        designation: 'Support',
        role: 'staff',
        password: VIEWER.temp,
        permissions: ['devices.view', 'remote.view'],
        scope: { all: true, branch_ids: [], room_ids: [] },
      },
    })
    expect(created.status(), await created.text()).toBe(201)
    await page.request.post('/api/auth/logout')
    await apiLogin(page, VIEWER.username, VIEWER.temp)
    const changed = await page.request.post('/api/auth/change-password', {
      data: { current_password: VIEWER.temp, new_password: VIEWER.password },
    })
    expect(changed.status()).toBe(204)
    await page.close()
  })

  test('a super admin starts a terminal session, copies the link and ends it', async ({ page, context }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/devices\/\d+\/remote$/, 403) // the first start answers step_up_required
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await recordOpens(page)
    await apiLogin(page)
    await page.context().clearCookies({ name: 'orbit_stepup' })
    const pc = await onlinePc(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)

    await page.getByRole('button', { name: /^Remote/ }).click()
    const menu = page.getByRole('menu')
    await expect(menu.getByRole('menuitem')).toHaveText([
      /^Desktop\s*See the screen and use/,
      /^Desktop — view only/,
      /^Terminal/,
      /^Files/,
    ])
    await bothThemes(page, 'remote menu')
    await expectEnglishOnly(page, 'remote menu')
    await menu.getByRole('menuitem', { name: /^Terminal/ }).click()
    await confirmItsMe(page, ADMIN.password)

    const panel = page.getByRole('dialog', { name: 'Remote session' })
    await expect(panel).toBeVisible()
    await expect(panel.getByText('Terminal', { exact: true })).toBeVisible()
    await expect(panel.getByText(/The link works until \d\d:\d\d/)).toBeVisible()
    await expect(panel.getByText(/sees a notice, and a bar/)).toBeVisible() // PCs: notify by default
    const urls = await opened(page)
    expect(urls).toHaveLength(1)
    expect(urls[0]).toMatch(/^https:\/\/mesh\.orbit:\d+\/sharing\?c=demo-/)
    await expect(panel.getByRole('link', { name: 'Open' })).toHaveAttribute('href', urls[0])
    await expect(panel.getByRole('link', { name: 'Open' })).toHaveAttribute('rel', /noopener/)
    await bothThemes(page, 'remote session panel')
    await screenshot(page, 'remote-session-1440-light')

    await panel.getByRole('button', { name: 'Copy link' }).click()
    await expect(panel.getByRole('button', { name: 'Copied' })).toBeVisible()
    await panel.getByRole('button', { name: 'End now' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Remote session ended' })).toBeVisible()
    await expect(panel).toBeHidden()

    // Audited: who opened what; never the link.
    const started = await (await page.request.get('/api/audit', { params: { action: 'remote.session' } })).json()
    expect(started.total).toBeGreaterThan(0)
    expect(JSON.stringify(started.items)).not.toContain(urls[0])
    const ended = await (await page.request.get('/api/audit', { params: { action: 'remote.session_end' } })).json()
    expect(ended.total).toBeGreaterThan(0)
    watch.expectClean()
  })

  test('RDP servers: Desktop says it shows the console, not the users’ sessions', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    const list = await (await page.request.get('/api/devices', { params: { type: 'rdp_server', limit: 50 } })).json()
    const server = (list.items as { id: number; online: string }[]).find((d) => d.online === 'online')
    expect(server, 'an online demo RDP server').toBeTruthy()
    await expect
      .poll(async () => (await (await page.request.get(`/api/devices/${server!.id}`)).json()).remote.mesh?.online, { timeout: 70_000 })
      .toBe(true)
    await page.goto(`/devices/${server!.id}`)
    await settle(page)

    await page.getByRole('button', { name: /^Remote/ }).click()
    const menu = page.getByRole('menu')
    await expect(menu.getByRole('menuitem', { name: /^Desktop\s*See the screen and use/ })).toContainText(
      "Shows the console (the screen at the server), not the Remote Desktop users' sessions. Use Screenshot to see each session.",
    )
    await expect(menu.getByText(/Shows the console/)).toHaveCount(1) // once, not under every desktop entry
    await bothThemes(page, 'remote menu (RDP server)')
    await page.keyboard.press('Escape')
    watch.expectClean()
  })

  test('view-only staff see only "Desktop — view only"; 375 px', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/devices\/\d+\/remote$/, 403)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await recordOpens(page)
    await apiLogin(page, VIEWER.username, VIEWER.password)
    const pc = await onlinePc(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)

    await page.getByRole('button', { name: /^Remote/ }).click()
    const menu = page.getByRole('menu')
    await expect(menu.getByRole('menuitem')).toHaveCount(1)
    await expect(menu.getByRole('menuitem')).toHaveText(/^Desktop — view only/)
    await expectNoOverflow(page, 'remote menu 375px')
    await bothThemes(page, 'remote menu 375px (view only)')
    await menu.getByRole('menuitem').click()
    await confirmItsMe(page, VIEWER.password)

    const panel = page.getByRole('dialog', { name: 'Remote session' })
    await expect(panel.getByText('Desktop — view only', { exact: true })).toBeVisible()
    const box = await panel.boundingBox()
    expect(box && box.x >= 0 && box.x + box.width <= 375, 'panel inside the screen').toBe(true)
    await expectNoOverflow(page, 'remote panel 375px')
    await bothThemes(page, 'remote panel 375px')
    await screenshot(page, 'remote-session-375-light')
    expect(await opened(page)).toHaveLength(1)

    // The server refuses anything else for this right, whatever the page does.
    const r = await page.request.post(`/api/devices/${pc.id}/remote`, { data: { kinds: ['desktop'], view_only: false } })
    expect(r.status()).toBe(403)
    expect((await r.json()).detail).toBe('Missing permission: remote.control')
    // No settings card for staff.
    await page.goto('/settings')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Remote control' })).toHaveCount(0)
    watch.expectClean()
  })

  test('Settings → Remote control: connection, consent per device type, link minutes', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/remote\/settings$/, 403)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.context().clearCookies({ name: 'orbit_stepup' })
    await page.goto('/settings')
    await settle(page)

    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Remote control' }) })
    await expect(card.getByText('Demo', { exact: true })).toBeVisible()
    await expect(card.getByText(/^\d+ approved devices? whose Orbit agent reported (its|their) MeshCentral id$/)).toBeVisible()
    await expect(card.getByLabel('Servers', { exact: true })).toHaveValue('none')
    await expect(card.getByLabel('PCs', { exact: true })).toHaveValue('notify')
    await bothThemes(page, 'remote settings')

    await card.getByLabel('PCs', { exact: true }).selectOption('prompt')
    await card.getByLabel('Session link works for (minutes)').fill('2')
    await expect(card.getByText('A whole number from 5 to 480')).toBeVisible()
    await expect(card.getByRole('button', { name: 'Save' })).toBeDisabled()
    await card.getByLabel('Session link works for (minutes)').fill('30')
    await card.getByRole('button', { name: 'Save' }).click()
    await confirmItsMe(page, ADMIN.password)
    await expect(page.getByRole('status').filter({ hasText: 'Remote control settings saved' })).toBeVisible()
    const saved = await (await page.request.get('/api/remote/settings')).json()
    expect(saved.session_minutes).toBe(30)
    expect(saved.consent.pc).toBe('prompt')

    await page.setViewportSize({ width: 375, height: 812 })
    await page.reload()
    await settle(page)
    await expect(page.getByLabel('PCs', { exact: true })).toHaveValue('prompt')
    await expectNoOverflow(page, 'remote settings 375px')
    await bothThemes(page, 'remote settings 375px')
    await screenshot(page, 'remote-settings-375-light')

    // Back to the defaults for the other specs (the grant is still valid).
    const reset = await page.request.patch('/api/remote/settings', { data: { consent: { pc: 'notify' }, session_minutes: 60 } })
    expect(reset.status()).toBe(200)
    watch.expectClean()
  })
})
