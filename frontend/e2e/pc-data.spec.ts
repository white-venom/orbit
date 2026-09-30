// Agent 0.2.4 PC data (Phase 2b) on the device page, demo mode: the alias in the header, the new Hardware rows
// (cable or Wi-Fi, monitors, keyboard and mouse, printers) and security rows (disk encryption, local admins, screen
// lock, Windows Firewall), the Activity tab (work hours and app usage, and the personal-data rule for staff without
// the report rights) and the Events tab (USB drives, crashes, admin changes, filters). axe light + dark, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const SHOWCASE = 'HO-R1-PC01' // the demo PC with every kind of PC data (backend app/demo_pc_data.py)
const WIFI_PC = 'HO-R2-PC04'
const suffix = Date.now().toString().slice(-5)
const STAFF = { username: `pcdata${suffix}`, password: 'staff-password-1', next: 'staff-password-2' }

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get('/api/devices', { params: { q: hostname, state: 'approved' } })
  const items = (await res.json()).items as { id: number; hostname: string }[]
  const d = items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

test.describe.configure({ mode: 'serial' })

test.describe('PC data (agent 0.2.4)', () => {
  test('overview: alias, hardware and security rows', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })
    const id = await deviceId(page, SHOWCASE)
    expect((await page.request.patch(`/api/devices/${id}`, { data: { alias: 'Accounts desk 1' } })).status()).toBe(200)

    await page.goto(`/devices/${id}`)
    await settle(page)
    // The alias is the big name; the Windows name stays beside it.
    await expect(page.getByRole('heading', { level: 1, name: 'Accounts desk 1' })).toBeVisible()
    await expect(page.getByText(SHOWCASE, { exact: true }).first()).toBeVisible()

    const hw = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Hardware', exact: true }) })
    await expect(hw.getByText('Connection')).toBeVisible()
    await expect(hw.getByText('Cable', { exact: true })).toBeVisible()
    await expect(hw.getByText('Monitors (2)')).toBeVisible()
    await expect(hw.getByRole('list', { name: 'Monitors' }).getByRole('listitem')).toHaveCount(2)
    await expect(hw.getByText('HID Keyboard Device')).toBeVisible()
    await expect(hw.getByRole('list', { name: 'Printers' })).toContainText('HP LaserJet Pro M404')

    const sec = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Software & security' }) })
    await expect(sec.getByText('Disk encryption')).toBeVisible()
    await expect(sec.getByText('BitLocker, system drive')).toBeVisible()
    await expect(sec.getByText('Local admins (3)')).toBeVisible()
    await expect(sec.getByRole('list', { name: 'Local admin accounts' }).getByRole('listitem')).toHaveCount(3)
    await expect(sec.getByText('On, after 10 min')).toBeVisible()
    await expect(sec.getByText('Public: on')).toBeVisible()
    // Three local admins is more than the rule allows: the security issue list says so.
    await expect(page.getByText('3 local admin accounts')).toBeVisible()

    await bothThemes(page, 'device overview with PC data')
    await expectEnglishOnly(page, 'device overview with PC data')
    await screenshot(page, 'pc-data-overview-1440-light')

    // A PC on Wi-Fi shows the network name and signal.
    await page.goto(`/devices/${await deviceId(page, WIFI_PC)}`)
    await settle(page)
    await expect(page.getByText(/^Connected by Wi-Fi \(Orbit-Office(-5G)?, \d+ %/)).toBeVisible()

    expect((await page.request.patch(`/api/devices/${id}`, { data: { alias: '' } })).status()).toBe(200)
    watch.expectClean()
  })

  test('activity tab: work hours per day and user, days picker', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    const id = await deviceId(page, SHOWCASE)
    await page.goto(`/devices/${id}?tab=activity`)
    await settle(page)
    await expect(page.getByRole('tab', { name: 'Activity' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('heading', { name: 'Work hours' })).toBeVisible()
    const days = page.locator('li[aria-label]').filter({ has: page.locator('h3') })
    await expect(days).toHaveCount(7)
    await expect(page.getByText(/of 7 days with activity/)).toBeVisible()
    // Per-user rows with apps (the super admin has both report rights).
    await expect(page.getByRole('list', { name: /^Top apps of / }).first()).toBeVisible()
    await expect(page.getByText('Most used apps:')).toBeVisible()
    await bothThemes(page, 'activity tab')
    await expectEnglishOnly(page, 'activity tab')
    await screenshot(page, 'pc-data-activity-1440-light')

    await page.getByRole('radio', { name: '14 days' }).click()
    await settle(page)
    await expect(days).toHaveCount(14)
    await expect(page.getByRole('radio', { name: '14 days' })).toHaveAttribute('aria-checked', 'true')
    watch.expectClean()
  })

  test('events tab: USB drives, crashes and admin changes with filters', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    const id = await deviceId(page, SHOWCASE)
    await page.goto(`/devices/${id}`)
    await settle(page)
    await page.getByRole('tab', { name: 'Events' }).click()
    await settle(page)
    const list = page.getByRole('list', { name: 'Events' })
    await expect(list.getByText('USB drive', { exact: true }).first()).toBeVisible()
    await expect(list.getByText('Blue screen', { exact: true }).first()).toBeVisible()
    await expect(list.getByText('Admin added', { exact: true }).first()).toBeVisible()
    await bothThemes(page, 'events tab')
    await expectEnglishOnly(page, 'events tab')
    await screenshot(page, 'pc-data-events-1440-light')

    const filters = page.getByRole('group', { name: 'Show events' })
    await filters.getByRole('button', { name: /^USB drives/ }).click()
    await settle(page)
    await expect(filters.getByRole('button', { name: /^USB drives/ })).toHaveAttribute('aria-pressed', 'true')
    const kinds = await list.locator('li span.rounded-sm').allInnerTexts()
    expect(kinds.length).toBeGreaterThan(0)
    expect(new Set(kinds.map((k) => k.trim()))).toEqual(new Set(['USB drive']))
    await expect(list).toContainText('Serial number')

    await filters.getByRole('button', { name: /^Admin changes/ }).click()
    await settle(page)
    await expect(list.getByText('Admin removed', { exact: true })).toBeVisible()
    await expect(list.getByText('USB drive', { exact: true })).toHaveCount(0)
    watch.expectClean()
  })

  test('staff without the report rights see daily totals only', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' }) // no colour transitions while axe checks the themes
    await apiLogin(page)
    await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })
    const tree = (await (await page.request.get('/api/tree')).json()) as { id: number; code: string }[]
    const ho = tree.find((b) => b.code === 'HO')!.id
    const made = await page.request.post('/api/users', {
      data: {
        username: STAFF.username,
        full_name: 'PC data viewer',
        designation: 'IT staff',
        role: 'staff',
        password: STAFF.password,
        permissions: ['devices.view'],
        scope: { all: false, branch_ids: [ho] },
      },
    })
    expect(made.status(), await made.text()).toBe(201)
    const id = await deviceId(page, SHOWCASE)
    await page.context().clearCookies()
    await apiLogin(page, STAFF.username, STAFF.password)
    await page.request.post('/api/auth/change-password', { data: { current_password: STAFF.password, new_password: STAFF.next } })
    await apiLogin(page, STAFF.username, STAFF.next)

    await page.goto(`/devices/${id}?tab=activity`)
    await settle(page)
    await expect(page.getByText('Daily totals only.')).toBeVisible()
    await expect(page.getByText(/of 7 days with activity/)).toBeVisible()
    await expect(page.getByRole('list', { name: /^Top apps of / })).toHaveCount(0)
    await expect(page.getByText('Most used apps:')).toHaveCount(0)
    await bothThemes(page, 'activity tab, totals only')
    watch.expectClean()
  })

  test('375 px: activity and events fit the screen', async ({ page }) => {
    const watch = watchPage(page)
    await page.setViewportSize({ width: 375, height: 800 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    const id = await deviceId(page, SHOWCASE)
    for (const tab of ['activity', 'events'] as const) {
      await page.goto(`/devices/${id}?tab=${tab}`)
      await settle(page)
      await expectNoOverflow(page, `${tab} tab 375`)
      await expectA11y(page, `${tab} tab 375`)
      await screenshot(page, `pc-data-${tab}-375-light`)
    }
    await page.goto(`/devices/${id}`)
    await settle(page)
    await expectNoOverflow(page, 'overview 375 with PC data')
    watch.expectClean()
  })
})
