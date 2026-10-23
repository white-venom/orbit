// Remote on an RDP server (queue item T4), demo mode: the Remote menu lists the console and each signed-in Remote
// Desktop user (Screen); Desktop then asks for the chosen user's session (the link carries tsid=<session id>), the
// panel says that user sees the notice; "Shadow this session" shows the mstsc /shadow command the server builds
// (audited, /control only on request). Settings: servers don't offer "Ask first", users' sessions have their own
// setting. axe light + dark, 1440 and 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

interface User {
  session_id: number
  username: string
  state: string
  client_name: string | null
  station?: string | null
}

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
const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** An online demo RDP server whose MeshCentral link is up, with a connected Remote Desktop user in its live list. */
async function serverWithUsers(page: Page): Promise<{ id: number; hostname: string; user: User }> {
  const list = await (await page.request.get('/api/devices', { params: { type: 'rdp_server', limit: 50 } })).json()
  const ids = (list.items as { id: number; online: string }[]).filter((d) => d.online === 'online').map((d) => d.id)
  expect(ids.length, 'online demo RDP servers').toBeGreaterThan(0)
  let found: { id: number; hostname: string; user: User } | null = null
  await expect
    .poll(
      async () => {
        for (const id of ids) {
          const d = await (await page.request.get(`/api/devices/${id}`)).json()
          const user = ((d.users ?? []) as User[]).find(
            (u) => u.station !== 'Console' && u.client_name && u.state === 'active',
          )
          if (d.remote.mesh?.online && d.users_totals && user) {
            found = { id, hostname: d.hostname, user }
            return true
          }
        }
        return false
      },
      { timeout: 70_000, message: 'an online demo RDP server with a Remote Desktop user' },
    )
    .toBe(true)
  return found!
}

async function confirmItsMe(page: Page, password: string) {
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await expect(step).toBeVisible()
  await step.getByLabel('Your password').fill(password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(step).toBeHidden()
}

test.describe.configure({ mode: 'serial' })

test.describe("remote on an RDP server: one user's session", () => {
  test("pick a user's session, open its desktop, then shadow it (1440 px)", async ({ page, context }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/devices\/\d+\/remote$/, 403) // the first start answers step_up_required
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await recordOpens(page)
    await apiLogin(page)
    await page.context().clearCookies({ name: 'orbit_stepup' })
    const server = await serverWithUsers(page)
    const user = server.user
    const name = escape(user.username)
    await page.goto(`/devices/${server.id}`)
    await settle(page)

    await page.getByRole('button', { name: /^Remote/ }).click()
    const menu = page.getByRole('menu')
    const screens = menu.getByRole('group', { name: 'Screen' })
    await expect(screens).toBeVisible()
    const consoleItem = screens.getByRole('menuitemradio', { name: /^Console/ })
    await expect(consoleItem).toHaveAttribute('aria-checked', 'true')
    await expect(consoleItem).toContainText(/The screen at the server/)
    const userItem = screens.getByRole('menuitemradio', { name: new RegExp(`^${name}\\s*from ${escape(user.client_name!)}`) })
    await expect(userItem).toBeVisible()
    await expect(menu.getByText('Terminal and Files work on the whole machine.', { exact: false })).toBeVisible()
    await expect(menu.getByText('Console only')).toHaveCount(0) // demo MeshCentral: sessions can be asked for
    await expect(menu.getByRole('menuitem', { name: /^Shadow this session/ })).toHaveCount(0) // the console: no shadow
    await bothThemes(page, 'remote menu, RDP server')
    await expectEnglishOnly(page, 'remote menu, RDP server')

    // Picking a session keeps the menu open; Desktop now asks for it.
    await userItem.click()
    await expect(userItem).toHaveAttribute('aria-checked', 'true')
    const desktop = menu.getByRole('menuitem', { name: /^Desktop\s*See the screen and use/ })
    await expect(desktop).toContainText(`Asks for ${user.username}'s session`)
    await expect(menu.getByRole('menuitem', { name: /^Shadow this session/ })).toBeVisible()
    await screenshot(page, 'remote-server-menu-1440-light')
    await desktop.click()
    await confirmItsMe(page, ADMIN.password)

    const panel = page.getByRole('dialog', { name: 'Remote session' })
    await expect(panel).toBeVisible()
    await expect(panel.getByText(`Desktop · asked for ${user.username}'s session`, { exact: true })).toBeVisible()
    await expect(panel.getByText(`${user.username} sees a notice, and a bar at the top of their session`)).toBeVisible()
    const urls = await opened(page)
    expect(urls).toHaveLength(1)
    expect(urls[0]).toMatch(new RegExp(`^https://mesh\\.orbit:\\d+/sharing\\?c=demo-[0-9a-f]+&tsid=${user.session_id}$`))
    await bothThemes(page, 'remote panel, user session')
    await panel.getByRole('button', { name: 'Close' }).click()

    // Shadow this session: the server's command, with /control only when asked.
    await page.getByRole('button', { name: /^Remote/ }).click()
    await page.getByRole('menu').getByRole('menuitemradio', { name: new RegExp(`^${name}\\s*from`) }).click()
    await page.getByRole('menu').getByRole('menuitem', { name: /^Shadow this session/ }).click()
    const dialog = page.getByRole('dialog', { name: `Shadow ${user.username}'s session` })
    await expect(dialog).toBeVisible()
    const command = dialog.getByLabel('Shadow command')
    await expect(command).toHaveText(new RegExp(`^mstsc /v:\\S+ /shadow:${user.session_id}$`))
    // Users' sessions are on "Notice and bar": Windows shadowing has no notice-only mode, so no /noConsentPrompt.
    await expect(dialog.getByRole('checkbox', { name: /Don't ask/ })).toHaveCount(0)
    await dialog.getByRole('checkbox', { name: /Control the session/ }).click()
    await expect(command).toHaveText(new RegExp(`^mstsc /v:\\S+ /shadow:${user.session_id} /control$`))
    await dialog.getByRole('button', { name: 'Copy command' }).click()
    await expect(dialog.getByRole('button', { name: 'Copied' })).toBeVisible()
    expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(/^mstsc \/v:\S+ \/shadow:\d+ \/control$/)
    await expect(dialog.getByText(/Set rules for remote control of Remote Desktop Services user sessions/)).toBeVisible()
    await bothThemes(page, 'shadow dialog')
    await screenshot(page, 'remote-server-shadow-1440-light')
    await dialog.getByRole('button', { name: 'Close' }).first().click()
    await expect(dialog).toBeHidden()

    // Audited: the session asked for (in the browser), the desktop never silent, and each shadow command with its flags.
    const started = await (await page.request.get('/api/audit', { params: { action: 'remote.session' } })).json()
    const text = JSON.stringify(started.items)
    expect(text).toContain(`"user":"${user.username}"`)
    expect(text).toContain('"chosen_in":"browser"')
    expect(text).not.toContain(urls[0])
    const shadowed = await (await page.request.get('/api/audit', { params: { action: 'remote.shadow' } })).json()
    expect(shadowed.total).toBeGreaterThanOrEqual(2)
    expect(JSON.stringify(shadowed.items)).toContain('"control":true')
    watch.expectClean()
  })

  test('the Screen list and the shadow dialog fit a phone (375 px)', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/devices\/\d+\/remote\/shadow$/, 403) // step_up_required first
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await apiLogin(page)
    await page.context().clearCookies({ name: 'orbit_stepup' })
    const server = await serverWithUsers(page)
    await page.goto(`/devices/${server.id}`)
    await settle(page)

    await page.getByRole('button', { name: /^Remote/ }).click()
    const menu = page.getByRole('menu')
    await expect(menu.getByRole('group', { name: 'Screen' })).toBeVisible()
    const box = await menu.boundingBox()
    expect(box && box.x >= 0 && box.x + box.width <= 375, 'menu inside the screen').toBe(true)
    await expectNoOverflow(page, 'remote menu RDP server 375px')
    await bothThemes(page, 'remote menu RDP server 375px')
    await screenshot(page, 'remote-server-menu-375-light')

    await menu.getByRole('menuitemradio', { name: new RegExp(`^${escape(server.user.username)}\\s*from`) }).click()
    await menu.getByRole('menuitem', { name: /^Shadow this session/ }).click()
    await confirmItsMe(page, ADMIN.password)
    const dialog = page.getByRole('dialog', { name: `Shadow ${server.user.username}'s session` })
    await expect(dialog).toBeVisible()
    const dbox = await dialog.boundingBox()
    expect(dbox && dbox.x >= 0 && dbox.x + dbox.width <= 375, 'dialog inside the screen').toBe(true)
    await expectNoOverflow(page, 'shadow dialog 375px')
    await bothThemes(page, 'shadow dialog 375px')
    await screenshot(page, 'remote-server-shadow-375-light')
    watch.expectClean()
  })

  test(`Settings: no "Ask first" for servers; users' sessions have their own setting`, async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.goto('/settings?open=remote')
    await settle(page)
    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Remote control' }) })
    for (const label of ['Servers', 'RDP servers']) {
      const select = card.getByLabel(label, { exact: true })
      await expect(select).toHaveValue('none')
      await expect(select.locator('option')).toHaveText(['No notice', 'Notice and bar'])
    }
    await expect(card.getByText(/^No Ask first: nobody sits at a server's console\. The desktop always gives at least a notice/)).toBeVisible()
    await expect(card.getByText(/Servers and RDP servers no longer offer Ask first/)).toBeVisible()
    const users = card.getByLabel("Remote Desktop users' sessions", { exact: true })
    await expect(users).toHaveValue('notify')
    await expect(users.locator('option')).toHaveText(['No notice', 'Notice and bar', 'Ask first'])
    await bothThemes(page, "remote settings with users' sessions")
    watch.expectClean()
  })
})
