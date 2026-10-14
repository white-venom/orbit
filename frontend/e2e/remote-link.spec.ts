// T7: "Remote control: ..." on the device page when remote control should work but doesn't (why, is it antivirus,
// "Repair remote control"), and the Devices filter "Remote control broken". The broken link is added to the real
// device detail with page.route (it comes from the PC's agent and MeshCentral); the repair request is answered there
// too (the demo server has no signed installer). 1440 px and 375 px, light and dark, no sideways scroll.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, moreFilter, screenshot, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} (${theme})`)
    await screenshot(page, `${label.replace(/\W+/g, '-')}-${theme}`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

const link = {
  state: 'blocked',
  reason:
    'Microsoft Defender flagged the MeshCentral agent on this PC (HackTool:Win64/Meshagent!MSR, 2026-10-10: Quarantine), ' +
    "so it can't connect.",
  fix: 'On the PC, allow it in Windows Security (restore it from Protection history, or add an exclusion for C:\\Program Files\\Mesh Agent), then use Repair remote control.',
  antivirus: 'yes',
  broken: true,
  applies: true,
  report: {
    service: 'stopped',
    start_type: 'auto',
    exe: false,
    server_host: 'mesh.orbit',
    server_port: 8443,
    server_ours: true,
    group_ours: true,
    checked_host: 'mesh.orbit',
    checked_port: 8443,
    reachable: true,
    defender_threat: 'HackTool:Win64/Meshagent!MSR',
    defender_at: '2026-10-10T08:00:00Z',
    defender_action: 'Quarantine',
    checked_at: new Date().toISOString(),
  },
  can_repair: true,
  repair_blocker: null,
  repair: null as null | Record<string, unknown>,
}

test('a broken remote-control link says why and asks the PC to repair it', async ({ page }) => {
  const watch = watchPage(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await apiLogin(page)
  const list = await (await page.request.get('/api/devices', { params: { q: 'BR1-R1-PC01' } })).json()
  const id = (list.items as { id: number; hostname: string }[]).find((d) => d.hostname === 'BR1-R1-PC01')!.id
  let posts = 0
  await page.route(`**/api/devices/${id}`, async (route) => {
    const res = await route.fetch()
    const json = await res.json()
    await route.fulfill({ response: res, json: { ...json, remote_link: link } })
  })
  await page.route(`**/api/devices/${id}/remote-link/repair`, async (route) => {
    posts++
    link.repair = {
      status: 'requested',
      requested_at: new Date().toISOString(),
      requested_by: 'admin',
      sent_at: null,
      finished_at: null,
      detail: null,
    }
    await route.fulfill({ json: link })
  })

  await page.goto(`/devices/${id}`)
  await settle(page)
  const chip = page.getByRole('button', { name: 'Remote control: blocked by antivirus. Show why' })
  await expect(chip).toBeVisible()
  await chip.click()
  const panel = page.getByRole('dialog', { name: 'Remote control' })
  await expect(panel).toContainText('Microsoft Defender flagged the MeshCentral agent')
  await expect(panel).toContainText('Yes: Microsoft Defender flagged the MeshCentral agent')
  await expect(panel).toContainText('Program file (MeshAgent.exe)')
  await bothThemes(page, 'remote link 1440')
  await expectEnglishOnly(page, 'remote link')

  await page.setViewportSize({ width: 375, height: 812 })
  await settle(page)
  await expect(panel).toBeVisible()
  await bothThemes(page, 'remote link 375')
  await page.setViewportSize({ width: 1440, height: 900 })

  await panel.getByRole('button', { name: 'Repair remote control' }).click()
  const ask = page.getByRole('dialog', { name: 'Repair remote control on BR1-R1-PC01?' })
  await expect(ask).toContainText('reinstalls its MeshCentral agent')
  await ask.getByRole('button', { name: 'Repair', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Repair asked' })).toBeVisible()
  expect(posts).toBe(1)
  // The device page refetches after the repair: a route still fetching then ends quietly with the test.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  watch.expectClean()
})

test('the Devices filter "Remote control broken"', async ({ page }) => {
  const watch = watchPage(page)
  await apiLogin(page)
  await page.goto('/devices?remote=broken')
  await settle(page)
  const select = await moreFilter(page, 'Remote control')
  await expect(select).toHaveValue('broken')
  await expect(select.locator('option:checked')).toHaveText('Remote control broken')
  await page.keyboard.press('Escape')
  await page.setViewportSize({ width: 375, height: 812 })
  await settle(page)
  await expectNoOverflow(page, 'devices remote filter 375')
  await page.setViewportSize({ width: 1440, height: 900 })
  await (await moreFilter(page, 'Remote control')).selectOption('')
  await expect(page).not.toHaveURL(/remote=/)
  watch.expectClean()
})
