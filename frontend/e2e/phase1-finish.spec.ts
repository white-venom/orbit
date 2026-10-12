// Phase 1 finish: add / edit / remove networks, approve or ignore unknown devices, the Security page's
// "not reported" numbers, the firewall "no data" hint and the device Edit button.
// Checks axe in light and dark, overflow (1440 px and 375 px), English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

function rows(page: Page, caption: string) {
  return page.getByRole('table', { name: caption }).locator('tbody tr')
}

async function a11yBothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0) // no hover styles in the scan
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} ${theme}`)
  }
}

async function onPhone(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 800 })
  await page.waitForTimeout(300)
  await expectNoOverflow(page, `${label} at 375 px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

test.describe('Phase 1 finish', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('networks: a public IP is sent to Lines → Add internet line with the IP filled in', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/networks')
    await settle(page)
    await page.getByRole('button', { name: 'Add network' }).click()
    const dialog = page.getByRole('dialog', { name: 'Add network' })
    await dialog.getByLabel('Network').fill('192.168.9.14')
    await dialog.getByRole('button', { name: '192.168.9.0/24' }).click()
    await expect(dialog.getByLabel('Network')).toHaveValue('192.168.9.0/24')
    await dialog.getByLabel('Network').fill('115.241.72.138')
    await dialog.getByLabel('Name').fill('LINE')
    await expect(dialog.getByText('An internet (public) IP: it belongs on the Lines page.')).toBeVisible()
    await dialog.getByRole('button', { name: 'Add it as an internet line' }).click()
    await expect(page).toHaveURL(/\/lines$/)
    const line = page.getByRole('dialog', { name: 'Add internet line' })
    await expect(line).toBeVisible()
    await expect(line.getByLabel('Name')).toHaveValue('LINE')
    await expect(line.getByLabel('Static IPs')).toHaveValue('115.241.72.138')
    watch.expectClean()
  })

  test('networks: add with checks, edit, remove, and firewall networks explain why they stay', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/networks')
    await settle(page)

    await page.getByRole('button', { name: 'Add network' }).click()
    const dialog = page.getByRole('dialog', { name: 'Add network' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('Network').fill('10.4')
    await dialog.getByLabel('Gateway').fill('10.99.0.1')
    await dialog.getByRole('button', { name: 'Add network' }).click()
    await expect(dialog.getByText('Not a valid network, e.g. 192.168.5.0/24')).toBeVisible()
    await dialog.getByLabel('Network').fill('10.44.0.9/24')
    await expect(dialog.getByText('Saved as 10.44.0.0/24')).toBeVisible()
    await expect(dialog.getByText('The gateway must be inside 10.44.0.0/24')).toBeVisible()
    await dialog.getByLabel('Gateway').fill('10.44.0.1')
    await dialog.getByLabel('Name').fill('Guest Wi-Fi')
    await dialog.getByLabel('Purpose').selectOption('internet')
    await dialog.getByLabel('Branch').selectOption({ label: 'Head Office' })
    await dialog.getByLabel('VLAN').fill('44')
    await a11yBothThemes(page, 'add network dialog')
    await dialog.getByRole('button', { name: 'Add network' }).click()
    await expect(page.getByRole('status').filter({ hasText: '10.44.0.0/24 added' })).toBeVisible()
    const row = rows(page, 'Networks').filter({ hasText: '10.44.0.0/24' })
    await expect(row).toContainText('Guest Wi-Fi')
    await expect(row).toContainText('Added manually')

    // Edit: the dialog starts on the saved values; only the change is sent.
    await page.getByRole('button', { name: 'Edit 10.44.0.0/24' }).click()
    const edit = page.getByRole('dialog', { name: 'Edit 10.44.0.0/24' })
    await expect(edit.getByLabel('VLAN')).toHaveValue('44')
    await edit.getByLabel('Name').fill('Guest')
    const patched = page.waitForRequest((r) => /\/api\/networks\/\d+$/.test(r.url()) && r.method() === 'PATCH')
    await edit.getByRole('button', { name: 'Save changes' }).click()
    expect((await patched).postDataJSON()).toEqual({ name: 'Guest' })
    await expect(row).toContainText('Guest')

    // A firewall network: Remove explains why it can't go.
    await page.getByRole('button', { name: 'Remove 10.10.1.0/24' }).click()
    const blocked = page.getByRole('dialog', { name: "10.10.1.0/24 can't be removed" })
    await expect(blocked).toContainText('comes from a firewall')
    await blocked.getByRole('button', { name: 'Close', exact: true }).last().click()
    await expect(blocked).toHaveCount(0)

    // Remove the new one: the confirm dialog names it.
    await page.getByRole('button', { name: 'Remove 10.44.0.0/24' }).click()
    const confirm = page.getByRole('dialog', { name: 'Remove 10.44.0.0/24?' })
    await expect(confirm).toContainText('10.44.0.0/24 (Guest)')
    await a11yBothThemes(page, 'remove network dialog')
    await confirm.getByRole('button', { name: 'Remove network' }).click()
    await expect(page.getByRole('status').filter({ hasText: '10.44.0.0/24 removed' })).toBeVisible()
    await expect(row).toHaveCount(0)

    await a11yBothThemes(page, 'networks with actions')
    await expectEnglishOnly(page, 'networks with actions')
    await onPhone(page, 'networks')
    await screenshot(page, 'phase1-networks')
    watch.expectClean()
  })

  test('pending: approve an unknown device as a printer, ignore another and restore it', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/pending')
    await settle(page)
    const unknown = rows(page, 'Unknown devices')
    await expect(unknown.filter({ hasText: '192.168.5.201' })).toHaveCount(1)

    await page.getByRole('button', { name: 'Approve 192.168.5.201' }).click()
    const dialog = page.getByRole('dialog', { name: 'Approve 192.168.5.201' })
    await expect(dialog.getByLabel('Type')).toHaveValue('printer') // the scan saw printer ports
    await dialog.getByRole('button', { name: 'Approve' }).click()
    await expect(dialog.getByText('Choose a room', { exact: true })).toBeVisible()
    const room = dialog.getByLabel('Room')
    const value = await room.locator('option', { hasText: /Head Office → Accounts/ }).getAttribute('value')
    await room.selectOption(value!)
    await dialog.getByLabel('Name').fill('HO-R1-PRN09')
    await a11yBothThemes(page, 'approve unknown dialog')
    await dialog.getByRole('button', { name: 'Approve' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'HO-R1-PRN09 approved as printer' })).toBeVisible()
    await expect(unknown.filter({ hasText: '192.168.5.201' })).toHaveCount(0)

    await page.getByRole('button', { name: 'Ignore 192.168.5.202' }).click()
    await expect(page.getByRole('status').filter({ hasText: '192.168.5.202 ignored' })).toBeVisible()
    await expect(unknown.filter({ hasText: '192.168.5.202' })).toHaveCount(0)
    const ignored = rows(page, 'Ignored devices').filter({ hasText: '192.168.5.202' })
    await expect(ignored).toHaveCount(1)
    await expect(ignored).toContainText('by admin')
    await a11yBothThemes(page, 'pending with ignored devices')
    await expectEnglishOnly(page, 'pending with ignored devices')
    await onPhone(page, 'pending')
    await screenshot(page, 'phase1-pending-unknown')

    await page.getByRole('button', { name: 'Restore 192.168.5.202' }).click()
    await expect(page.getByRole('status').filter({ hasText: '192.168.5.202 is back in Unknown devices' })).toBeVisible()
    await expect(unknown.filter({ hasText: '192.168.5.202' })).toHaveCount(1)
    await expect(page.getByRole('table', { name: 'Ignored devices' })).toHaveCount(0)

    // Both actions are in the audit log in plain English.
    await page.goto('/admin/audit')
    await settle(page)
    await expect(page.getByText('Ignored an unknown device').first()).toBeVisible()
    await expect(page.getByText('Restored an ignored device').first()).toBeVisible()
    watch.expectClean()
  })

  test('security: "not reported" opens the devices that have not reported', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/security')
    await settle(page)
    const link = page.getByRole('link', { name: '1 not reported' })
    await expect(link).toBeVisible()
    await link.click()
    await expect(page).toHaveURL(/\/devices\?not_reported=updates/)
    await settle(page)
    await expect(page.getByRole('button', { name: 'Clear filter: Windows Update not reported' })).toBeVisible()
    await expect(page.getByText(/have not sent their Windows Update status yet/)).toBeVisible()
    await expect(rows(page, 'Devices')).toHaveCount(1)
    await expect(rows(page, 'Devices').first()).toContainText('HO-R1-TRD01')
    await a11yBothThemes(page, 'devices not reported')
    await expectEnglishOnly(page, 'devices not reported')
    await onPhone(page, 'devices not reported')

    await page.getByRole('button', { name: 'Clear filter: Windows Update not reported' }).click()
    await expect(page).not.toHaveURL(/not_reported/)
    await expect(page.getByText(/have not sent their Windows Update status yet/)).toHaveCount(0)
    watch.expectClean()
  })

  test('firewalls: a firewall with no data says so and shows how to connect it', async ({ page }) => {
    const watch = watchPage(page)
    // Demo firewalls always report stats, so add one that has sent nothing yet (a just-added firewall).
    await page.route('**/api/firewalls', async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { items: Record<string, unknown>[] }
      body.items.push({
        ...body.items[0],
        id: 9999,
        name: 'BR3-FGT-NEW',
        brand: 'fortigate',
        model: null,
        mgmt_ip: '10.10.3.1',
        branch_id: null,
        branch_name: null,
        firmware: null,
        health: 'unknown',
        online: 'unknown',
        cpu_pct: null,
        mem_pct: null,
        sessions: null,
        uptime_seconds: null,
        wan: [],
        vpn_tunnels: [],
        threats_24h: null,
        api_connected: false,
        snmp_connected: false,
        snmp_saved: false,
        api_saved: false,
      })
      await route.fulfill({ response: res, json: body })
    })
    await page.goto('/firewalls')
    await settle(page)
    // Only the new firewall has no data: the demo ones report stats and don't show the hint.
    await expect(page.getByText(/^No data from this firewall yet\./)).toHaveCount(1)
    await page.getByRole('button', { name: 'How to connect' }).click()
    const pop = page.getByRole('dialog', { name: 'How to connect BR3-FGT-NEW' })
    await expect(pop).toContainText('FortiGate by SNMP')
    await expect(pop).toContainText('setup guide 04 (firewall preparation)') // plain words, no file path
    await a11yBothThemes(page, 'firewall how to connect')
    await expectEnglishOnly(page, 'firewall how to connect')
    await screenshot(page, 'phase1-firewall-no-data')
    await page.keyboard.press('Escape')
    await expect(pop).toHaveCount(0)
    await onPhone(page, 'firewalls')
    watch.expectClean()
  })

  test('device page: Edit changes the name shown in Orbit and the notes', async ({ page }) => {
    const watch = watchPage(page)
    const res = await page.request.get('/api/devices?q=HO-R1-PC01&limit=5')
    const dev = ((await res.json()) as { items: { id: number; hostname: string }[] }).items.find((d) => d.hostname === 'HO-R1-PC01')!
    await page.goto(`/devices/${dev.id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-R1-PC01' })).toBeVisible()
    await settle(page)
    await page.getByRole('button', { name: 'Edit', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Edit HO-R1-PC01' })
    await expect(dialog.getByLabel('Name')).toHaveValue('HO-R1-PC01')
    await dialog.getByLabel('Notes').fill('Reception desk, shared by two people')
    await a11yBothThemes(page, 'edit device dialog')
    await dialog.getByRole('button', { name: 'Save changes' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'HO-R1-PC01 saved' })).toBeVisible()
    await expect(page.getByText('Reception desk, shared by two people')).toBeVisible()
    await expectEnglishOnly(page, 'device page after edit')

    // Reset for the other specs.
    expect((await page.request.patch(`/api/devices/${dev.id}`, { data: { notes: null } })).ok()).toBeTruthy()
    watch.expectClean()
  })
})
