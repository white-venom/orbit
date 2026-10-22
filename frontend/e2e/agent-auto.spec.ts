// T1b: Admin → Agent updates → Automatic updates (super admins): the card (off / on, the version it would roll out and
// why), the settings dialog (on/off with "confirm it's you", pilot devices, soak time, thresholds, market hours), and the
// Devices list's "Orbit agent" column and filter. axe in light and dark, 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, moreFilter, screenshot, settle, watchPage, openAllSections } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

interface AutoData {
  settings: { enabled: boolean; pilot_device_ids: number[]; soak_hours: number; min_successes: number; max_failures: number; market_hours_guard: boolean }
  platforms: { platform: string; target_version: string | null; target_why: string; run: unknown }[]
}

async function autoData(page: Page): Promise<AutoData> {
  const r = await page.request.get('/api/agent-updates/auto')
  expect(r.status()).toBe(200)
  return (await r.json()) as AutoData
}

test.describe('automatic agent updates', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('turn automatic updates on with pilot devices, then off again', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/admin/agent-updates')
    await settle(page)
    await openAllSections(page)
    const card = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: /^Automatic updates/ }) }).first()
    await expect(card).toContainText('Off')
    // Demo versions have no package files: nothing would roll out, and the card says why.
    await expect(card.getByRole('region', { name: 'Automatic updates for Windows' })).toContainText('No version with its package files is published yet')
    await expect(card).toContainText('Nothing rolls out by itself while automatic updates are off')
    await bothThemes(page, 'automatic updates card')

    await card.getByRole('button', { name: 'Automatic updates settings' }).click()
    const dlg = page.getByRole('dialog', { name: 'Automatic updates' })
    await expect(dlg).toBeVisible()
    await expect(dlg.getByText('None picked: the devices in rooms named "Lab" or "Test" are the pilots (none there: 5 online PCs that are not trading PCs).')).toBeVisible()
    await dlg.getByRole('checkbox', { name: /Roll out new versions automatically/ }).click()
    const picks = dlg.getByRole('group', { name: 'Pilot devices' }).getByRole('checkbox')
    await picks.nth(0).click()
    await picks.nth(1).click()
    await expect(dlg.getByText('2 picked. They get each new version first.')).toBeVisible()
    await dlg.getByLabel('Soak time per stage').selectOption('48')
    await dlg.getByLabel('Successes needed').fill('3')
    await bothThemes(page, 'automatic updates settings')
    await dlg.getByLabel('Pause after failures').fill('0')
    await dlg.getByRole('button', { name: 'Save' }).click()
    await expect(dlg.getByRole('alert')).toHaveText('Use whole numbers from 1 to 50')
    await dlg.getByLabel('Pause after failures').fill('1')
    await dlg.getByRole('button', { name: 'Save' }).click()
    // Turning it on asks "confirm it's you".
    watch.allow(/^\/api\/agent-updates\/auto$/, 403)
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(confirm).toBeHidden()
    await expect(dlg).toHaveCount(0)
    await expect(page.getByRole('status').filter({ hasText: 'Automatic updates are on' })).toBeVisible()
    await expect(card).toContainText('On')
    await expect(card).toContainText('each stage after 2 days with at least 3 updated and none failed. Pauses itself after 1 failed.')
    await expect(card.getByRole('region', { name: 'Automatic updates for Windows' })).toContainText('2 pilot devices (picked)')
    const data = await autoData(page)
    expect(data.settings).toMatchObject({ enabled: true, soak_hours: 48, min_successes: 3, max_failures: 1, market_hours_guard: true })
    expect(data.settings.pilot_device_ids).toHaveLength(2)
    await screenshot(page, 'agent-auto-1440-light')

    // ---- 375 px
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'automatic updates 375px')
    await expectA11y(page, 'automatic updates 375px')
    await page.setViewportSize({ width: 1440, height: 900 })
    await expectEnglishOnly(page, 'automatic updates')

    // ---- off again (no confirmation needed for that)
    await card.getByRole('button', { name: 'Automatic updates settings' }).click()
    await dlg.getByRole('checkbox', { name: /Roll out new versions automatically/ }).click()
    await dlg.getByRole('button', { name: 'Save' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Automatic updates are off' })).toBeVisible()
    expect((await autoData(page)).settings.enabled).toBe(false)
    const audit = await page.request.get('/api/audit', { params: { action: 'agent_update.auto_settings', limit: 10 } })
    expect(((await audit.json()) as { items: unknown[] }).items.length).toBeGreaterThanOrEqual(2)
    watch.expectClean()
  })

  test('the Devices list shows and filters the Orbit agent version', async ({ page }) => {
    const watch = watchPage(page)
    const list = (await (await page.request.get('/api/devices', { params: { limit: 500 } })).json()) as {
      items: { hostname: string; agent_version: string | null }[]
    }
    const versions = [...new Set(list.items.map((d) => d.agent_version).filter((v): v is string => !!v))]
    expect(versions.length).toBeGreaterThan(0)
    await page.goto('/devices')
    await settle(page)
    const filter = await moreFilter(page, 'Orbit agent version')
    await expect(filter.getByRole('option', { name: `Orbit agent ${versions[0]}` })).toHaveCount(1)
    await filter.selectOption(versions[0])
    await expect(page).toHaveURL(new RegExp(`agent=${versions[0].replace(/\./g, '\\.')}`))
    const want = list.items.filter((d) => d.agent_version === versions[0]).length
    await expect(page.getByText(`${want} devices`, { exact: true })).toBeVisible()
    // The column: one tick in Columns.
    await page.getByRole('button', { name: /Columns/ }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Orbit agent version' }).click()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('columnheader', { name: 'Orbit agent' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Devices' }).getByRole('row').nth(1)).toContainText(versions[0])
    // The Columns menu closed the "More filters" popover: open it again.
    await (await moreFilter(page, 'Orbit agent version')).selectOption('none')
    const none = list.items.filter((d) => !d.agent_version).length
    await expect(page.getByText(`${none} devices`, { exact: true })).toBeVisible()
    await bothThemes(page, 'devices with the agent column')
    watch.expectClean()
  })
})
