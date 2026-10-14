// Wake-on-LAN (queue item T10), demo mode: a PC whose network card has "Wake on Magic Packet" off. The device page's
// "Wake from sleep" card, the Power menu's wake state, Sleep's warning with the extra tick, "Fix wake settings" with
// the network-drop tick, and the Devices list filter. axe light + dark, 1440 and 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, moreFilter, screenshot, settle, watchPage } from './helpers'

const SLEEP_TICK = 'I understand: someone at the PC must press its power button to wake it'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function signIn(page: Page) {
  await apiLogin(page)
  expect((await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })).status()).toBe(200)
}

/** An office PC Orbit can't wake (its card's Wake on Magic Packet is off) that the power rules let sleep right now. */
async function pcOrbitCantWake(page: Page): Promise<{ id: number; hostname: string }> {
  const res = await page.request.get('/api/devices', { params: { wake: 'no', type: 'pc', state: 'approved', limit: 200 } })
  expect(res.status()).toBe(200)
  for (const d of (await res.json()).items as { id: number; hostname: string }[]) {
    const info = await (await page.request.get(`/api/devices/${d.id}/power`)).json()
    const magicOff = (info.wake?.checks ?? []).some((c: { key: string; state: string }) => c.key === 'magic' && c.state === 'bad')
    if (info.linked && magicOff && info.wake.fixable && !info.refusals.sleep && !info.skips.sleep) return d
  }
  throw new Error('no demo PC with Wake on Magic Packet off that may sleep now')
}

test.describe.configure({ mode: 'serial' })

test.describe('wake from sleep', () => {
  test('the card, the Sleep warning with its tick, Fix wake settings and the Devices filter', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await signIn(page)
    const pc = await pcOrbitCantWake(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)

    // The device page: the state, the reason and the checks.
    await expect(page.getByText('Wake from sleep', { exact: true })).toBeVisible()
    await expect(page.getByText('Can’t be woken').first()).toBeVisible()
    await expect(page.getByText(/'Wake on Magic Packet' is off on/).first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Fix wake settings' })).toBeVisible()

    // The Power menu shows the wake state and offers the fix.
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    const menu = page.getByRole('menu')
    await expect(menu.getByText('Wake from sleep:')).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: 'Fix wake settings…' })).toBeVisible()
    await bothThemes(page, 'power menu with the wake state')
    await menu.getByRole('menuitem', { name: 'Sleep', exact: true }).click()

    // Sleep: the warning, and the button waits for the tick.
    const dialog = page.getByRole('dialog', { name: `Put ${pc.hostname} to sleep?` })
    await expect(dialog.getByText('Orbit can’t wake this PC again.')).toBeVisible()
    await expect(dialog.getByText(/Someone at the PC must press its power button to wake it/)).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Sleep now' })).toBeDisabled()
    await bothThemes(page, 'sleep warning')
    await expectEnglishOnly(page, 'sleep warning')
    await screenshot(page, 'power-sleep-wake-warning-1440-light')
    await dialog.getByRole('checkbox', { name: SLEEP_TICK }).click()
    await expect(dialog.getByRole('button', { name: 'Sleep now' })).toBeEnabled()
    await dialog.getByRole('button', { name: 'Sleep now' }).click()
    await expect(dialog.getByText(`Sleep sent to ${pc.hostname}`)).toBeVisible()
    await dialog.getByRole('button', { name: 'Close' }).first().click()
    const audit = await (await page.request.get('/api/audit', { params: { action: 'power.sleep' } })).json()
    expect(audit.items[0].detail.confirmed_no_wake).toMatch(/Wake on Magic Packet/)

    // Fix wake settings: the network-drop tick, then the job.
    await page.getByRole('button', { name: 'Fix wake settings' }).click()
    const fix = page.getByRole('dialog', { name: `Fix wake settings on ${pc.hostname}?` })
    await expect(fix.getByText(/turns on “Wake on Magic Packet”/)).toBeVisible()
    const go = fix.getByRole('button', { name: 'Fix wake settings' })
    await expect(go).toBeDisabled()
    await bothThemes(page, 'fix wake settings dialog')
    await screenshot(page, 'power-fix-wake-1440-light')
    await fix.getByRole('checkbox', { name: /network drops for a few seconds/ }).click()
    // People signed in on the demo PC: their sessions drop too, so a second tick is needed before the job can start.
    const usersTick = fix.getByRole('checkbox', { name: /signed in; their session will drop/ })
    if (await usersTick.isVisible()) {
      await expect(go).toBeDisabled()
      await usersTick.click()
    }
    await go.click()
    await expect(fix.getByText('Started.')).toBeVisible()
    await expect(fix.getByRole('link', { name: 'Open the job' })).toHaveAttribute('href', /\/control\/jobs\/\d+$/)
    await fix.getByRole('button', { name: 'Close' }).first().click()

    // The Devices list filter.
    await page.goto('/devices?wake=no')
    await settle(page)
    await expect(await moreFilter(page, 'Wake from sleep')).toHaveValue('no')
    await expect(page.getByRole('link', { name: pc.hostname }).or(page.getByText(pc.hostname, { exact: true })).first()).toBeVisible()
    watch.expectClean()
  })

  test('the Sleep warning and the fix dialog fit 375 px', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await signIn(page)
    const pc = await pcOrbitCantWake(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Sleep', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: `Put ${pc.hostname} to sleep?` })
    await expect(dialog.getByRole('checkbox', { name: SLEEP_TICK })).toBeVisible()
    await expectNoOverflow(page, 'sleep warning 375px')
    const box = await dialog.boundingBox()
    expect(box && box.x >= 0 && box.x + box.width <= 375, 'dialog inside the screen').toBe(true)
    await bothThemes(page, 'sleep warning 375px')
    await screenshot(page, 'power-sleep-wake-warning-375-light')
    // "Fix wake settings" from the warning.
    await dialog.getByRole('button', { name: 'Fix wake settings' }).click()
    const fix = page.getByRole('dialog', { name: `Fix wake settings on ${pc.hostname}?` })
    await expect(fix.getByRole('checkbox', { name: /network drops for a few seconds/ })).toBeVisible()
    await expectNoOverflow(page, 'fix wake settings 375px')
    await bothThemes(page, 'fix wake settings 375px')
    await screenshot(page, 'power-fix-wake-375-light')
    await fix.getByRole('button', { name: 'Cancel' }).click()
    // The card on the device page.
    await expect(page.getByText('Wake from sleep', { exact: true })).toBeVisible()
    await expectNoOverflow(page, 'device page with the wake card 375px')
    watch.expectClean()
  })
})
