// Linux follow-ups and the session helper note: an SSH logon reads "Remote (SSH)" in the login history; the Agent
// updates page lists Linux devices apart (their own version line, updated by the Linux installer); a Linux device's
// Disks card says "SMART reports it healthy" and it has no Activity / Events tabs; the Users tab shows the short
// "Old session helper" note. The demo data has no Linux device and no agent 0.3.0, so the API answers are adjusted
// with page.route. axe light + dark, English only, 375 px.
import { expect, test, type Page, type Route } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage, openAllSections } from './helpers'

const HELPER_NOTE = 'Old session helper: work hours for this user may be missing until they sign out once'

interface Dev {
  id: number
  hostname: string
  type: string
  state: string
  online?: string
  users_count?: number | null
  discovered_by?: string
}

async function demoDevices(page: Page): Promise<Dev[]> {
  const res = await page.request.get('/api/devices', { params: { limit: 500 } })
  return (await res.json()).items as Dev[]
}

async function bothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(300)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test.describe('Linux follow-ups', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('login history: an SSH logon reads "Remote (SSH)", not Remote Desktop', async ({ page }) => {
    const watch = watchPage(page)
    const [first] = await demoDevices(page)
    const base = {
      domain: null,
      source_host: null,
      source_device_id: null,
      reconnect: false,
      repeat_count: 1,
      first_at: null,
      password_check: false,
      in_rdp_session: null,
      device_id: first.id,
      hostname: 'ops-ubuntu-01',
      branch_name: 'Head Office',
      room_name: 'Server room',
    }
    const items = [
      { ...base, id: 2, at: '2026-10-04T08:00:01Z', event: 'logoff', username: 'sujeet', logon_type: 100, logon_type_label: 'Remote (SSH)', source_ip: '192.168.5.68' },
      { ...base, id: 1, at: '2026-10-04T08:00:00Z', event: 'logon', username: 'sujeet', logon_type: 100, logon_type_label: 'Remote (SSH)', source_ip: '192.168.5.68' },
    ]
    await page.route('**/api/logons?*', (route) => route.fulfill({ json: { items, total: items.length } }))
    await page.goto('/logins')
    await settle(page)
    const table = page.getByRole('table', { name: 'Login history' })
    const logon = table.locator('tbody tr').nth(1)
    await expect(logon).toContainText('Logged on')
    await expect(logon).toContainText('Remote (SSH)')
    await expect(logon).not.toContainText('Reconnected')
    await expect(table).not.toContainText('Remote Desktop')
    await logon.getByText('Remote (SSH)', { exact: true }).hover()
    await expect(page.getByRole('tooltip').filter({ hasText: 'SSH logon on a Linux device' })).toBeVisible()
    await bothThemes(page, 'login history with SSH rows')
    await expectEnglishOnly(page, 'login history with SSH rows')
    watch.expectClean()
  })

  test('agent updates: Linux devices are listed apart, with how they are updated', async ({ page }) => {
    const watch = watchPage(page)
    const [first] = await demoDevices(page)
    await page.route(/\/api\/agent-updates$/, async (route: Route) => {
      const res = await route.fetch()
      const body = await res.json()
      body.linux_devices = [
        {
          device_id: first.id,
          hostname: 'ops-ubuntu-01',
          type: 'server',
          branch_name: 'Head Office',
          room_name: 'Server room',
          current_version: '0.1.0',
          newer_installer: true,
          last_seen_at: new Date().toISOString(),
        },
      ]
      body.linux_installer_version = '0.1.1'
      await route.fulfill({ response: res, json: body })
    })
    await page.goto('/admin/agent-updates')
    await settle(page)
    const linuxSection = page.getByRole('region', { name: 'Linux devices' })
    await expect(linuxSection).toBeVisible()
    await openAllSections(page)
    const linuxToggle = linuxSection.getByRole('button', { name: /^Linux devices/ })
    if ((await linuxToggle.getAttribute('aria-expanded')) !== 'true') await linuxToggle.click()
    const table = page.getByRole('table', { name: 'Linux agent per device' })
    await expect(table).toBeVisible()
    await expect(table).toContainText('ops-ubuntu-01')
    await expect(table).toContainText('0.1.0')
    await expect(table).toContainText('Linux installer 0.1.1 is on the server')
    await expect(page.getByText(/The Windows versions and rollouts above don.t apply to it/)).toBeVisible()
    // Not in the Windows device list.
    await expect(page.getByRole('table', { name: 'Agent update status per device' })).not.toContainText('ops-ubuntu-01')
    await bothThemes(page, 'agent updates with Linux devices')
    await expectEnglishOnly(page, 'agent updates with Linux devices')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'agent updates with Linux devices at 375 px')
    watch.expectClean()
  })

  test('Linux device: SMART in the Disks card, no Activity / Events tabs', async ({ page }) => {
    const watch = watchPage(page)
    const server = (await demoDevices(page)).find((d) => d.type === 'server' && d.state === 'approved' && (d.discovered_by ?? 'agent') === 'agent')
    expect(server, 'a demo agent server').toBeTruthy()
    const id = server!.id
    await page.route(new RegExp(`/api/devices/${id}$`), async (route: Route) => {
      const res = await route.fetch()
      const d = await res.json()
      d.os_family = 'linux'
      d.os_name = 'Ubuntu 24.04.1 LTS'
      d.os = { ...d.os, name: 'Ubuntu 24.04.1 LTS', family: 'linux' }
      await route.fulfill({ response: res, json: d })
    })
    await page.route(new RegExp(`/api/devices/${id}/disk-health$`), (route: Route) =>
      route.fulfill({
        json: {
          device_id: id,
          state: 'ok',
          has_data: true,
          needs_agent: false,
          disks: [
            { model: 'Samsung SSD 980', serial: 'S64DNX0R', size_gb: 476.9, media: 'nvme', health: 'healthy', state: 'ok', temperature_c: 38, wear_pct: 2, power_on_hours: 900, reasons: [] },
          ],
        },
      }),
    )
    await page.goto(`/devices/${id}`)
    await settle(page)
    await expect(page.getByRole('heading', { level: 1 })).toContainText(server!.hostname)
    await expect(page.getByText(/^SMART reports it healthy/)).toBeVisible()
    await expect(page.getByText(/Windows reports it healthy/)).toHaveCount(0)
    await expect(page.getByRole('tab', { name: /^Activity/ })).toHaveCount(0)
    await expect(page.getByRole('tab', { name: /^Events/ })).toHaveCount(0)
    watch.expectClean()
  })

  test('users tab: the "Old session helper" note under the user', async ({ page }) => {
    const watch = watchPage(page)
    const pc = (await demoDevices(page)).find((d) => d.type === 'pc' && d.online === 'online' && d.users_count === 1)
    expect(pc, 'an online demo PC with one user').toBeTruthy()
    await page.route(new RegExp(`/api/devices/${pc!.id}$`), async (route: Route) => {
      const res = await route.fetch()
      const d = await res.json()
      d.users = (d.users ?? []).map((u: Record<string, unknown>) => ({ ...u, helper_version: '0.3.0', helper_note: HELPER_NOTE }))
      await route.fulfill({ response: res, json: d })
    })
    await page.goto(`/devices/${pc!.id}?tab=users`)
    await settle(page)
    const table = page.getByRole('table', { name: 'Logged-in users' })
    // 0.6.4: a small dot by the name (the note on hover) and one summary line above the table, not a line per row.
    await expect(page.getByText('1 user runs an older session helper')).toBeVisible()
    await expect(table.getByText(HELPER_NOTE)).toHaveCount(0)
    await table.getByLabel(HELPER_NOTE).hover()
    await expect(page.getByRole('tooltip').filter({ hasText: `${HELPER_NOTE} (session helper 0.3.0)` })).toBeVisible()
    await bothThemes(page, 'users tab with the helper note')
    await expectEnglishOnly(page, 'users tab with the helper note')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'users tab with the helper note at 375 px')
    watch.expectClean()
  })
})
