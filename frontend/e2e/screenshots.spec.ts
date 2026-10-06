// Phase 2: screenshots (req 17) and disk health (req 28) in demo mode.
// - Take a screenshot: confirm -> the demo backend makes a placeholder picture -> a viewer shows it.
// - The device "Disks" card shows disk health; the Security page shows the disk-health tile and list.
// axe light + dark, 375 px, English only, no overflow.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

/** A grant so a control action (the screenshot) does not stop for "Confirm it's you". */
async function grantStepUp(page: Page) {
  const r = await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })
  expect(r.status()).toBe(200)
}

/** An approved, online PC that runs the agent, once the demo MeshCentral lists it online: Screenshot follows the
 *  remote-control link like Remote does (disabled with the reason while MeshCentral isn't connected). */
async function agentPc(page: Page): Promise<{ id: number; hostname: string }> {
  // Head-office PCs, like remote.spec.ts: the demo MeshCentral links them.
  const res = await page.request.get('/api/devices', { params: { q: 'HO-R1-PC', limit: 50 } })
  const items = (await res.json()).items as { id: number; hostname: string; type: string; state: string; online: string; discovered_by?: string }[]
  const pc = items.find((d) => d.type === 'pc' && d.state === 'approved' && d.online === 'online' && (d.discovered_by ?? 'agent') === 'agent')
  expect(pc, 'an online demo agent PC').toBeTruthy()
  await expect
    .poll(async () => (await (await page.request.get(`/api/devices/${pc!.id}`)).json()).remote.mesh?.online, {
      timeout: 70_000,
      message: 'the demo MeshCentral sync lists the PC online',
    })
    .toBe(true)
  return { id: pc!.id, hostname: pc!.hostname }
}

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test('take a screenshot: confirm, then a picture per session', async ({ page }) => {
  const watch = watchPage(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await apiLogin(page)
  await grantStepUp(page)
  const pc = await agentPc(page)
  await page.goto(`/devices/${pc.id}`)
  await settle(page)

  await page.getByRole('button', { name: 'Screenshot' }).click()
  const dialog = page.getByRole('dialog', { name: `Screenshot of ${pc.hostname}` })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText("Takes a picture of every signed-in user's screen. It is logged in the audit log.")).toBeVisible()
  await expectEnglishOnly(page, 'screenshot confirm')

  await dialog.getByRole('button', { name: 'Take screenshot' }).click()

  // The demo backend makes a placeholder picture; the viewer shows it.
  const img = dialog.locator('img').first()
  await expect(img).toBeVisible()
  await expect.poll(async () => img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0), {
    timeout: 15_000,
  }).toBe(true)
  await bothThemes(page, 'screenshot viewer')
  await screenshot(page, 'screenshot-viewer-1440-light')
  // Two "Close" controls (the header X and the footer button): the footer one is last.
  await dialog.getByRole('button', { name: 'Close' }).last().click()
  await expect(dialog).toBeHidden()

  // The take is in the audit log.
  const audit = await (await page.request.get('/api/audit', { params: { action: 'remote.screenshot' } })).json()
  expect(audit.total).toBeGreaterThan(0)
  watch.expectClean()
})

test('screenshot dialog fits 375 px', async ({ page }) => {
  const watch = watchPage(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 375, height: 812 })
  await apiLogin(page)
  await grantStepUp(page)
  const pc = await agentPc(page)
  await page.goto(`/devices/${pc.id}`)
  await settle(page)

  await page.getByRole('button', { name: 'Screenshot' }).click()
  const dialog = page.getByRole('dialog', { name: `Screenshot of ${pc.hostname}` })
  await dialog.getByRole('button', { name: 'Take screenshot' }).click()
  await expect(dialog.locator('img').first()).toBeVisible()
  await expectNoOverflow(page, 'screenshot dialog 375px')
  const box = await dialog.boundingBox()
  expect(box && box.x >= 0 && box.x + box.width <= 375, 'dialog inside the screen').toBe(true)
  await bothThemes(page, 'screenshot dialog 375px')
  await screenshot(page, 'screenshot-viewer-375-light')
  watch.expectClean()
})

test('device Disks card and the Security disk-health section', async ({ page }) => {
  const watch = watchPage(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await apiLogin(page)

  // Device page: the Disks card with a health badge.
  const pc = await agentPc(page)
  await page.goto(`/devices/${pc.id}`)
  await settle(page)
  const disksCard = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Disks' }) }).first()
  await expect(disksCard).toBeVisible()
  await expect(disksCard.getByText(/Healthy|Warning|Needs attention|Not reported/).first()).toBeVisible()

  // Security page: the disk-health tile and the list of devices that need attention.
  await page.goto('/security')
  await settle(page)
  const section = page.locator('section[aria-label="Disk health"]')
  await expect(section.getByRole('heading', { name: 'Disk health' })).toBeVisible()
  await expect(section.getByText('Disks need attention')).toBeVisible()
  const firstRow = section.getByRole('link').first()
  await expect(firstRow).toBeVisible()
  await expectEnglishOnly(page, 'security disk health')
  await expectNoOverflow(page, 'security disk health')
  await bothThemes(page, 'security disk health')
  await screenshot(page, 'security-disk-health-1440-light')

  // Clicking a device in the list opens its page.
  await firstRow.click()
  await expect(page).toHaveURL(/\/devices\/\d+$/)
  watch.expectClean()
})
