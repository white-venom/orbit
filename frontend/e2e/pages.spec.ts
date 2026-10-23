// Visits every screen as the super admin and checks, for each one:
// no console errors or failed requests, no sideways overflow at 1440 and 375 px,
// axe (serious/critical) in light and dark theme, English-only text, and screenshots.
import { expect, test, type Page } from '@playwright/test'
import {
  apiLogin,
  expectA11y,
  expectEnglishOnly,
  expectNoOverflow,
  screenshot,
  setTheme,
  settle,
  watchPage,
  type Theme,
} from './helpers'

interface Screen {
  name: string
  path: string | ((page: Page) => Promise<string>)
  heading: string | RegExp
}

async function firstDeviceId(page: Page, type: string, q: string): Promise<number> {
  const res = await page.request.get(`/api/devices?type=${type}&q=${q}&limit=1`)
  expect(res.ok()).toBeTruthy()
  const body = (await res.json()) as { items: { id: number }[] }
  expect(body.items.length).toBeGreaterThan(0)
  return body.items[0].id
}

const SCREENS: Screen[] = [
  { name: 'overview', path: '/', heading: 'Overview' },
  { name: 'devices', path: '/devices', heading: 'Devices' },
  { name: 'device-pc', path: async (p) => `/devices/${await firstDeviceId(p, 'pc', 'HO-R1-PC0')}`, heading: /^HO-R1-PC0/ },
  { name: 'device-rdp-server', path: async (p) => `/devices/${await firstDeviceId(p, 'rdp_server', 'HO-SR-RDP0')}`, heading: /^HO-SR-RDP0/ },
  { name: 'pending', path: '/pending', heading: 'Pending devices' },
  { name: 'rdp', path: '/rdp', heading: 'RDP sessions' },
  { name: 'logins', path: '/logins', heading: 'Login history' },
  { name: 'security', path: '/security', heading: 'Security' },
  { name: 'copy-paste', path: '/reports/copy-paste', heading: 'Copy-paste' },
  { name: 'lines', path: '/lines', heading: 'Lines' },
  { name: 'firewalls', path: '/firewalls', heading: 'Firewalls' },
  { name: 'networks', path: '/networks', heading: 'Networks' },
  { name: 'staff', path: '/admin/staff', heading: 'Staff' },
  { name: 'audit', path: '/admin/audit', heading: 'Audit log' },
  { name: 'settings', path: '/settings', heading: 'Settings' },
]

async function open(page: Page, s: Screen) {
  const path = typeof s.path === 'string' ? s.path : await s.path(page)
  await page.goto(path)
  await expect(page.getByRole('heading', { level: 1, name: s.heading })).toBeVisible()
  await settle(page)
}

async function checkTheme(page: Page, s: Screen, theme: Theme) {
  await setTheme(page, theme)
  await expect(page.getByRole('heading', { level: 1, name: s.heading })).toBeVisible()
  await settle(page)
  await expectA11y(page, `${s.name} (${theme}, ${page.viewportSize()?.width}px)`)
}

test.describe('every screen', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  for (const s of SCREENS) {
    test(s.name, async ({ page }) => {
      const watch = watchPage(page)

      // Desktop, light
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.goto('/')
      await open(page, s)
      await checkTheme(page, s, 'light')
      await expectNoOverflow(page, `${s.name} 1440px`)
      await expectEnglishOnly(page, s.name)
      await screenshot(page, `${s.name}-1440-light`)

      // Desktop, dark
      await checkTheme(page, s, 'dark')
      await screenshot(page, `${s.name}-1440-dark`)

      // Phone, light (and a dark axe pass at this width too)
      await page.setViewportSize({ width: 375, height: 812 })
      await checkTheme(page, s, 'light')
      await expectNoOverflow(page, `${s.name} 375px`)
      await screenshot(page, `${s.name}-375-light`)
      await checkTheme(page, s, 'dark')
      await expectNoOverflow(page, `${s.name} 375px dark`)

      watch.expectClean()
    })
  }

  test('overview: the Orbit server card (request 148)', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    const card = page.locator('main')
    await expect(page.getByRole('heading', { name: 'Orbit server' })).toBeVisible()
    // The demo server shows sensible numbers: the VM (CPU, RAM, disk), the two databases and the host's drives.
    await expect(card.getByRole('meter', { name: /^CPU: \d+ %/ })).toBeVisible()
    await expect(card.getByRole('meter', { name: 'RAM: 1.9 GB of 5.9 GB' })).toBeVisible()
    await expect(card.getByRole('meter', { name: 'Disk: 21 GB of 96 GB' })).toBeVisible()
    await expect(card.getByText('Orbit', { exact: true }).first()).toBeVisible()
    await expect(card.getByText('Zabbix', { exact: true })).toBeVisible()
    await expect(card.getByRole('meter', { name: /^Drive C:: .* GB free/ })).toBeVisible()
    await expect(card).not.toContainText('No data')
    await expectA11y(page, 'overview with the Orbit server card (light)')
    await setTheme(page, 'dark')
    await expectA11y(page, 'overview with the Orbit server card (dark)')
    await setTheme(page, 'light')
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'overview 375px with the Orbit server card')
    await expectEnglishOnly(page, 'orbit server card')
    watch.expectClean()
  })

  test('device detail: every tab, both themes', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto(`/devices/${await firstDeviceId(page, 'rdp_server', 'HO-SR-RDP01')}`)
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP01' })).toBeVisible()
      for (const tab of ['Network', 'Open ports', 'Software', 'RDP sessions', 'Logins']) {
        await page.getByRole('tab', { name: new RegExp(`^${tab}`) }).click()
        await settle(page)
        await expectA11y(page, `device tab ${tab} (${theme})`)
        await expectNoOverflow(page, `device tab ${tab}`)
        await expectEnglishOnly(page, `device tab ${tab}`)
        if (theme === 'light') await screenshot(page, `device-tab-${tab.toLowerCase().replace(/\s+/g, '-')}-1440-light`)
      }
      await page.getByRole('tab', { name: 'Overview' }).click()
    }
    watch.expectClean()
  })

  test('login page', async ({ page }) => {
    await page.context().clearCookies()
    const watch = watchPage(page)
    for (const [width, height] of [
      [1440, 900],
      [375, 812],
    ] as const) {
      await page.setViewportSize({ width, height })
      await page.goto('/')
      for (const theme of ['light', 'dark'] as const) {
        await setTheme(page, theme)
        await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
        await expectA11y(page, `login (${theme}, ${width}px)`)
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true)
        if (width === 1440 || theme === 'light') await screenshot(page, `login-${width}-${theme}`)
      }
    }
    await expectEnglishOnly(page, 'login')
    watch.expectClean()
  })
})
