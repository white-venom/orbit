// Live-audit fixes (2026-09-28): RDP hosts (shared PCs host sessions too), session client labels, the shared-PC
// hint, "3 users", per-user CPU sums, login sources and reconnects, audit target names.
// Checks axe in light and dark, overflow at 1440 and 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const SHARED_PC = 'HO-R1-SPC01'

interface Dev {
  id: number
  hostname: string
  type: string
  online: string
}

async function device(page: Page, hostname: string): Promise<Dev> {
  const res = await page.request.get(`/api/devices?q=${encodeURIComponent(hostname)}&limit=50`)
  expect(res.ok()).toBeTruthy()
  const d = ((await res.json()) as { items: Dev[] }).items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!
}

async function setType(page: Page, id: number, type: string) {
  const res = await page.request.post('/api/devices/bulk-update', { data: { ids: [id], type } })
  expect(res.ok(), `type ${type}`).toBeTruthy()
}

/** axe + overflow in both themes, and English only. */
async function checkPage(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} ${theme}`)
  }
  await expectEnglishOnly(page, label)
}

/** Every table on the page fits its card: no column is cut off at this width. */
async function expectTablesFit(page: Page, label: string) {
  const cut = await page.evaluate(() =>
    Array.from(document.querySelectorAll('main table'))
      .map((t) => {
        const box = t.parentElement as HTMLElement
        return box.scrollWidth > box.clientWidth + 1 ? `${t.querySelector('caption')?.textContent ?? 'table'}: ${box.scrollWidth} > ${box.clientWidth}` : null
      })
      .filter(Boolean),
  )
  expect(cut, `tables cut off on ${label}`).toEqual([])
}

test.describe('RDP hosts and the live-audit fixes', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('overview and RDP page count the shared PC as an RDP host', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    const tile = page.locator('div.rounded-lg').filter({ has: page.getByText('RDP hosts up', { exact: true }) })
    await expect(tile).toContainText('1 shared PC')
    await expect(tile).toContainText('20 RDP servers')
    // The full name, never only its first word ("Welcome, Super." for "Super Admin").
    const me = (await (await page.request.get('/api/auth/me')).json()) as { full_name: string }
    await expect(page.getByText(me.full_name ? `Welcome, ${me.full_name}.` : 'Welcome back.', { exact: false }).first()).toBeVisible()

    await page.goto('/rdp')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'RDP hosts' })).toBeVisible()
    const spc = await device(page, SHARED_PC)
    const tileLink = page.getByRole('link').filter({ hasText: SHARED_PC }).first()
    await expect(tileLink).toContainText('Shared PC')
    if (spc.online === 'online') {
      // Its console session says "At the machine" (the same words as the login history), never for a disconnected one.
      await page.getByRole('combobox', { name: 'RDP host' }).selectOption(String(spc.id))
      await settle(page)
      await expect(page.getByText('At the machine', { exact: true }).first()).toBeVisible()
      await page.getByRole('combobox', { name: 'RDP host' }).selectOption('')
      await settle(page)
    }
    await expect(page.getByText('At the server', { exact: true })).toHaveCount(0)
    await checkPage(page, 'rdp page 1440')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'rdp page 375')
    await screenshot(page, 'rdp-hosts-375')
    watch.expectClean()
  })

  test('shared PC page: RDP sessions tab, Open RDP, "3 users", Users table fits', async ({ page }) => {
    const watch = watchPage(page)
    const spc = await device(page, SHARED_PC)
    await page.goto(`/devices/${spc.id}`)
    await settle(page)
    await expect(page.getByRole('button', { name: 'Open RDP' })).toBeVisible()
    await expect(page.getByRole('tab', { name: /^RDP sessions/ })).toBeVisible()
    if (spc.online === 'online') {
      // Several people logged in: a count that opens the Users tab, not one arbitrary name.
      await page.getByRole('button', { name: /^\d+ users$/ }).click()
      await expect(page.getByRole('tab', { name: /^Users/ })).toHaveAttribute('data-state', 'active')
      await settle(page)
      await expect(page.getByText(/^All users: CPU \d/)).toBeVisible()
      await expectTablesFit(page, 'users tab 1440')
    }
    await page.getByRole('tab', { name: /^RDP sessions/ }).click()
    await settle(page)
    await expect(page.getByText('Sessions on this machine', { exact: true })).toBeVisible()
    await checkPage(page, 'shared pc sessions tab')

    await page.getByRole('tab', { name: 'Logins' }).click()
    await settle(page)
    await expect(page.getByText('Reconnected').first()).toBeVisible()
    await expect(page.getByRole('table', { name: 'Login history' }).getByText(SHARED_PC)).toHaveCount(0) // never its own name as source
    await expectTablesFit(page, 'shared pc logins 1440')
    await screenshot(page, 'shared-pc-logins-1440')
    watch.expectClean()
  })

  test('a PC that looks like a shared PC gets the hint and the type change', async ({ page }) => {
    const watch = watchPage(page)
    const spc = await device(page, SHARED_PC)
    await setType(page, spc.id, 'pc')
    try {
      await page.goto(`/devices/${spc.id}`)
      await settle(page)
      // Read the state after the type change: the demo switches office PCs off after office hours.
      if ((await device(page, SHARED_PC)).online !== 'online') test.skip(true, 'the PC is offline in the demo right now')
      await expect(page.getByText(/^Looks like a Shared PC \(Windows Server, desktop, \d+ users\)\.$/)).toBeVisible()
      await checkPage(page, 'shared pc hint')
      await page.getByRole('button', { name: 'Change type' }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog.getByRole('combobox', { name: 'New type' })).toHaveValue('shared_pc')
      await dialog.getByRole('button', { name: 'Change type' }).click()
      await expect(page.getByText(/^Looks like a Shared PC/)).toHaveCount(0)
      expect((await device(page, SHARED_PC)).type).toBe('shared_pc')
    } finally {
      await setType(page, spc.id, 'shared_pc')
    }
    watch.expectClean()
  })

  test('login history: sources, no cut-off columns at 1440 px; audit names targets', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/logins')
    await settle(page)
    await expectTablesFit(page, 'login history 1440')
    await checkPage(page, 'login history')

    await page.goto('/admin/audit')
    await settle(page)
    await expect(page.getByText('Staff account: admin').first()).toBeVisible()
    await expect(page.getByText(/^Staff account #\d+$/)).toHaveCount(0)
    await checkPage(page, 'audit log')
    watch.expectClean()
  })
})
