// Phase 3 restrictions on the demo data: Control → Restrictions (tabs, compliance filters in the URL, profiles with
// "Confirm it's you"), the device page's Restrictions card (unlock with a reason, end early), the Security page tile
// and the emergency pause. axe in light and dark, 375 px, English only. Everything it changes is put back, because the
// e2e specs share one database.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function at375(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 812 })
  // The phone layout (menu button, no sidebar) is drawn one render after the resize.
  await expect(page.getByRole('button', { name: 'Open menu' })).toBeVisible()
  await settle(page)
  await expectNoOverflow(page, `${label} 375px`)
  await expectA11y(page, `${label} 375px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

async function confirmItsYou(page: Page) {
  const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
  await confirm.getByLabel('Your password').fill(ADMIN.password)
  await confirm.getByRole('button', { name: 'Confirm' }).click()
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get('/api/restrictions/compliance')
  const body = (await res.json()) as { items: { device_id: number; hostname: string }[] }
  const d = body.items.find((i) => i.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.device_id
}

test.describe('restrictions', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('Control → Restrictions: compliance filters, tabs, a11y and phone width', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Restrictions' }).click()
    await expect(page).toHaveURL(/\/control\/restrictions/)
    await expect(page.getByRole('heading', { level: 1, name: 'Restrictions' })).toBeVisible()
    await settle(page)
    const table = page.getByRole('table', { name: 'Restriction compliance' })
    await expect(table).toBeVisible()
    await expect(page.getByText(/\d+ of \d+ PCs compliant/)).toBeVisible()
    await expect(page.getByText('Trading PCs get stricter changes only when the market is closed')).toBeVisible()

    // Filters live in the URL: the overall state, then one setting with its own states.
    await page.getByLabel('State').selectOption({ label: 'Drift' })
    await expect(page).toHaveURL(/state=drift/)
    await settle(page)
    const rows = table.locator('tbody tr')
    expect(await rows.count()).toBeGreaterThan(0)
    for (const row of await rows.all()) await expect(row.getByText('Drift', { exact: true }).first()).toBeVisible()
    // A PC that stopped reporting after a drift has its own state (the demo has one).
    await page.getByLabel('State').selectOption({ label: 'Silent' })
    await expect(page).toHaveURL(/state=silent/)
    await settle(page)
    await expect(rows).toHaveCount(1)
    await expect(rows.first().getByText('No report since then')).toBeVisible()
    await page.getByLabel('Setting').selectOption({ label: 'USB storage' })
    await expect(page).toHaveURL(/setting=usb_storage/)
    await expect(page).not.toHaveURL(/state=/)
    await page.getByLabel('State').selectOption({ label: 'Restart pending' })
    await settle(page)
    await page.getByLabel('State').selectOption({ label: 'Any state' })
    await page.getByLabel('Setting').selectOption({ label: 'All settings' })
    await settle(page)
    await bothThemes(page, 'restrictions compliance')
    await expectEnglishOnly(page, 'restrictions compliance')
    await screenshot(page, 'restrictions-compliance-1440-light')
    await at375(page, 'restrictions compliance')

    // Profiles: the plan's examples; a super admin can edit them.
    await page.getByRole('tab', { name: 'Profiles' }).click()
    await expect(page).toHaveURL(/tab=profiles/)
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Standard office' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'RDP servers / shared PCs' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'New profile' })).toBeVisible()
    await bothThemes(page, 'restrictions profiles')
    await at375(page, 'restrictions profiles')

    // Request 174: Compare puts the profiles side by side (in the URL); "Only settings that differ" and the search
    // shorten the table; a profile can be left out.
    await page.getByRole('button', { name: 'Compare', exact: true }).click()
    await expect(page).toHaveURL(/view=compare/)
    const cmp = page.getByRole('table', { name: 'Profiles compared' })
    await expect(cmp).toBeVisible()
    await expect(cmp.getByRole('columnheader', { name: /^Standard office/ })).toBeVisible()
    const cmpRows = cmp.locator('tbody tr')
    const all = await cmpRows.count()
    expect(all).toBeGreaterThan(5)
    await page.getByText(/^Only settings that differ/).click()
    expect(await cmpRows.count()).toBeLessThanOrEqual(all)
    await page.getByText(/^Only settings that differ/).click()
    await page.getByRole('textbox', { name: 'Search a setting' }).fill('screen')
    await expect(cmpRows).toHaveCount(1)
    await page.getByRole('textbox', { name: 'Search a setting' }).fill('')
    await bothThemes(page, 'restrictions profiles compare')
    await at375(page, 'restrictions profiles compare')
    await screenshot(page, 'restrictions-profiles-compare')
    await page.getByRole('button', { name: 'Cards', exact: true }).click()
    await expect(page).not.toHaveURL(/view=compare/)

    // Assignments: the tree with each one's effective profile.
    await page.getByRole('tab', { name: 'Assignments' }).click()
    await settle(page)
    await expect(page.getByLabel('Default profile')).toHaveValue(/\d+/)
    await expect(page.getByLabel('Profile for Head Office → IT')).toBeVisible()
    await expect(page.getByText('uses IT (open) (Room)')).toBeVisible()
    await bothThemes(page, 'restrictions assignments')
    await at375(page, 'restrictions assignments')

    // Unlocks: the demo's active unlock with a countdown, and the history.
    await page.getByRole('tab', { name: 'Unlocks' }).click()
    await settle(page)
    const active = page.getByRole('table', { name: 'Active unlocks' })
    await expect(active.getByText('HO-R2-PC04')).toBeVisible()
    await expect(active.getByText(/min left/)).toBeVisible()
    await expect(page.getByRole('table', { name: 'Earlier unlocks' }).getByText('Install the DSC token driver')).toBeVisible()
    await bothThemes(page, 'restrictions unlocks')

    // Blocked activity
    await page.getByRole('tab', { name: 'Blocked activity' }).click()
    await settle(page)
    const blocked = page.getByRole('table', { name: 'Blocked activity' })
    await expect(blocked.getByText(/SanDisk|HP v236w/).first()).toBeVisible()
    await bothThemes(page, 'restrictions blocked')
    await at375(page, 'restrictions blocked')
    await expectEnglishOnly(page, 'restrictions blocked')
    watch.expectClean()
  })

  test('profiles: make one with "Confirm it\'s you", check the Wi-Fi and website rules, delete it', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/restrictions\/profiles/, 403) // the first save asks "Confirm it's you"
    await page.goto('/control/restrictions?tab=profiles')
    await settle(page)
    await page.getByRole('button', { name: 'New profile' }).click()
    const dialog = page.getByRole('dialog', { name: 'New restriction profile' })
    await dialog.getByLabel('Name').fill('E2E lab')
    await dialog.getByRole('radiogroup', { name: 'USB storage: mode' }).getByRole('radio', { name: 'Enforce' }).click()
    await dialog.getByLabel('USB storage: value').selectOption({ label: 'Blocked' })
    // Enforcing "office Wi-Fi only" without a network would cut PCs off their Wi-Fi: refused before saving.
    await dialog.getByRole('radiogroup', { name: 'Wi-Fi: mode' }).getByRole('radio', { name: 'Enforce' }).click()
    await dialog.getByLabel('Wi-Fi: value').selectOption({ label: 'Office Wi-Fi only' })
    await dialog.getByRole('button', { name: 'Make profile' }).click()
    await expect(dialog.getByRole('alert')).toContainText('at least one office network')
    await dialog.getByLabel(/Office Wi-Fi networks/).fill('OFFICE-HO, OFFICE-BR1')
    // Websites, allow only: refused without a site, a bad pattern is named as you type, *.site.com is saved as site.com.
    await dialog.getByRole('radiogroup', { name: 'Websites: mode' }).getByRole('radio', { name: 'Enforce' }).click()
    await dialog.getByLabel('Websites: value').selectOption({ label: 'Allow only these sites' })
    await dialog.getByRole('button', { name: 'Make profile' }).click()
    await expect(dialog.getByRole('alert')).toContainText('Websites: add at least one site')
    const sites = dialog.getByLabel('Sites that may open')
    await sites.fill('broker.in\nbad*host')
    await expect(dialog.getByText(/"bad\*host" is refused/)).toBeVisible()
    await sites.fill('broker.in\n*.NSEindia.com')
    await expect(dialog.getByText(/2 of 900 sites/)).toBeVisible()
    await expectA11y(page, 'profile dialog')
    await dialog.getByRole('button', { name: 'Make profile' }).click()
    await confirmItsYou(page)
    await expect(dialog).toBeHidden()
    const card = page.getByRole('heading', { name: 'E2E lab' })
    await expect(card).toBeVisible()
    await expect(page.getByText('Enforce: Office Wi-Fi only (OFFICE-HO, OFFICE-BR1)')).toBeVisible()
    await expect(page.getByText('Enforce: Allow only these sites (2 sites)')).toBeVisible()
    const saved = (await (await page.request.get('/api/restrictions/profiles')).json()) as {
      items: { name: string; settings: Record<string, { sites?: string[] }> }[]
    }
    expect(saved.items.find((p) => p.name === 'E2E lab')?.settings.websites.sites).toEqual(['broker.in', 'nseindia.com'])
    await page.getByRole('button', { name: 'Delete E2E lab' }).click()
    await page.getByRole('dialog', { name: 'Delete the profile "E2E lab"?' }).getByRole('button', { name: 'Delete profile' }).click()
    await expect(card).toHaveCount(0)
    const audit = await page.request.get('/api/audit', { params: { action: 'restrictions.profile_create' } })
    expect(((await audit.json()) as { items: unknown[] }).items.length).toBeGreaterThanOrEqual(1)
    watch.expectClean()
  })

  test('device page: unlock with a reason, countdown, end early', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/restrictions\/devices\/\d+\/unlocks/, 403)
    const id = await deviceId(page, 'HO-R2-PC07')
    await page.goto(`/devices/${id}`)
    await settle(page)
    await page.getByRole('tab', { name: 'Restrictions' }).click()
    await settle(page)
    const table = page.getByRole('table', { name: 'Restrictions on HO-R2-PC07' })
    await expect(table.getByText('USB storage')).toBeVisible()
    await expect(page.getByText('Profile Standard office')).toBeVisible()
    await bothThemes(page, 'device restrictions card')
    await screenshot(page, 'device-restrictions-card-1440-light')
    await page.getByRole('button', { name: 'Unlock USB storage' }).click()
    const dialog = page.getByRole('dialog', { name: 'Unlock USB storage on HO-R2-PC07' })
    await dialog.getByRole('button', { name: 'Unlock' }).click()
    await expect(dialog.getByText('Say why (at least 3 characters)')).toBeVisible()
    await dialog.getByLabel('For how long').selectOption({ label: '1 hour' })
    await dialog.getByLabel('Reason').fill('Copy the e2e test files')
    await expectA11y(page, 'unlock dialog')
    await dialog.getByRole('button', { name: 'Unlock' }).click()
    await confirmItsYou(page)
    await expect(dialog).toBeHidden()
    const unlocked = page.getByRole('region', { name: 'Active unlocks' })
    await expect(unlocked.getByText(/min left/)).toBeVisible()
    await expect(unlocked.getByText('Copy the e2e test files', { exact: false })).toBeVisible()
    await unlocked.getByRole('button', { name: 'End now' }).click()
    await page.getByRole('dialog', { name: 'End the USB storage unlock on HO-R2-PC07?' }).getByRole('button', { name: 'End unlock' }).click()
    await expect(page.getByRole('region', { name: 'Active unlocks' })).toHaveCount(0)
    await expectEnglishOnly(page, 'device restrictions card')
    await at375(page, 'device restrictions card')
    watch.expectClean()
  })

  test('a PC that went silent after a drift: a banner on its Restrictions card', async ({ page }) => {
    const watch = watchPage(page)
    const res = await page.request.get('/api/restrictions/compliance', { params: { state: 'silent' } })
    const items = ((await res.json()) as { items: { device_id: number }[] }).items
    expect(items).toHaveLength(1)
    await page.goto(`/devices/${items[0].device_id}`)
    await settle(page)
    await page.getByRole('tab', { name: 'Restrictions' }).click()
    await settle(page)
    await expect(page.getByText('Stopped reporting after a drift')).toBeVisible()
    await expect(page.getByText(/stopped reporting at|sent no restriction report since/)).toBeVisible()
    await bothThemes(page, 'silent device card')
    watch.expectClean()
  })

  test('Security tile and the emergency pause', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/restrictions\/pause/, 403)
    await page.goto('/security')
    await settle(page)
    const tile = page.getByRole('link', { name: /Restrictions compliant/ })
    await expect(tile).toBeVisible()
    await tile.click()
    await expect(page).toHaveURL(/\/control\/restrictions\?tab=compliance/)
    await settle(page)

    await page.getByRole('button', { name: 'Emergency pause' }).click()
    const dialog = page.getByRole('dialog', { name: 'Pause every restriction on every PC?' })
    await dialog.getByLabel('Reason').fill('E2E: check the pause')
    await dialog.getByRole('button', { name: 'Pause everything' }).click()
    await confirmItsYou(page)
    await expect(page.getByText('Emergency pause is on.')).toBeVisible()
    await expectA11y(page, 'restrictions paused')
    await page.getByRole('button', { name: 'End pause' }).click()
    await page.getByRole('dialog', { name: 'End the emergency pause?' }).getByRole('button', { name: 'End pause' }).click()
    await expect(page.getByText('Emergency pause is on.')).toHaveCount(0)
    watch.expectClean()
  })
})
