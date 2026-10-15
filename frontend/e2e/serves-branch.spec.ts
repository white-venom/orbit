// "RDP server serves a branch": device page card + edit dialog + re-apply rule preview, Locations
// "Servers for this branch", RDP page badges and filter, Pending filter, and the read-only view for
// branch staff. Checks axe in light and dark, overflow at 1440 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, setTheme, settle, watchPage } from './helpers'

interface Dev {
  id: number
  hostname: string
  serves_branch_id: number | null
  serves_room_id: number | null
}

async function device(page: Page, hostname: string): Promise<Dev> {
  const res = await page.request.get(`/api/devices?q=${encodeURIComponent(hostname)}&limit=50`)
  expect(res.ok()).toBeTruthy()
  const items = ((await res.json()) as { items: Dev[] }).items
  const d = items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!
}

async function branchId(page: Page, code: string): Promise<number> {
  const tree = (await (await page.request.get('/api/tree')).json()) as { id: number; code: string }[]
  return tree.find((b) => b.code === code)!.id
}

async function a11yBothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0) // no hover styles in the scan
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
  }
}

test.describe('RDP server serves a branch', () => {
  test('device page: serves branch card, edit dialog and re-apply preview', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    const srv = await device(page, 'HO-SR-RDP01')
    await page.goto(`/devices/${srv.id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP01' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('Serves Branch 1').first()).toBeVisible()
    const card = page
      .getByRole('heading', { name: 'Serves branch', exact: true })
      .locator('xpath=ancestor::div[contains(@class, "rounded-lg")][1]')
    await expect(card.getByText('Branch 1', { exact: true })).toBeVisible()

    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `rdp server detail (${theme})`)
      await expectNoOverflow(page, `rdp server detail ${theme}`)
    }
    await screenshot(page, 'serves-branch-device-dark')

    // Edit: choose a default room.
    await page.getByRole('button', { name: 'Edit the branch served by HO-SR-RDP01' }).click()
    const dialog = page.getByRole('dialog', { name: 'Branch served by HO-SR-RDP01' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Serves branch')).toHaveValue(String(srv.serves_branch_id))
    await dialog.getByLabel('Default room for new clients').selectOption({ label: 'Stores (R2)' })
    await a11yBothThemes(page, 'serves branch dialog')
    await expectEnglishOnly(page, 'serves branch dialog')
    await dialog.getByRole('button', { name: 'Save' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(card.getByText('Stores', { exact: true })).toBeVisible()

    // Re-apply rule: dry-run preview first, nothing changes until confirmed.
    await card.getByRole('button', { name: 'Re-apply server rule…' }).click()
    const rule = page.getByRole('dialog', { name: 'Re-apply server rule for HO-SR-RDP01' })
    await expect(rule).toBeVisible()
    await expect(rule.getByText(/will be placed/).first()).toBeVisible()
    await a11yBothThemes(page, 're-apply rule dialog')
    await expectEnglishOnly(page, 're-apply rule dialog')
    await rule.getByRole('button', { name: 'Cancel' }).click()

    // Reset for the other specs.
    const res = await page.request.patch(`/api/devices/${srv.id}`, { data: { serves_room_id: null } })
    expect(res.ok()).toBeTruthy()
    watch.expectClean()
  })

  test('Locations: servers for this branch, add and remove', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    const br1 = await branchId(page, 'BR1')
    await page.goto(`/admin/locations?branch_id=${br1}`)
    await settle(page)
    const list = page.getByRole('list', { name: 'Servers for Branch 1' })
    await expect(list.getByRole('listitem')).toHaveCount(5)
    await expect(list.getByRole('link', { name: 'HO-SR-RDP01' })).toBeVisible()

    await page.getByLabel('Server to add to Branch 1').selectOption({ label: 'HO-SR-RDP20' })
    await page.getByRole('button', { name: 'Add server' }).click()
    await expect(list.getByRole('listitem')).toHaveCount(6)
    await a11yBothThemes(page, 'locations servers for branch')
    await expectNoOverflow(page, 'locations servers for branch')
    await expectEnglishOnly(page, 'locations servers for branch')
    await screenshot(page, 'serves-branch-locations')

    await list.getByRole('button', { name: 'Stop HO-SR-RDP20 serving Branch 1' }).click()
    const confirm = page.getByRole('dialog', { name: 'Stop HO-SR-RDP20 serving Branch 1?' })
    await expect(confirm).toBeVisible()
    await confirm.getByRole('button', { name: 'Stop serving' }).click()
    await expect(list.getByRole('listitem')).toHaveCount(5)
    expect((await device(page, 'HO-SR-RDP20')).serves_branch_id).toBeNull()
    watch.expectClean()
  })

  test('RDP page: tiles show the served branch and filter by it; Pending has the several-branches filter', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await page.goto('/rdp')
    await settle(page)
    await expect(page.getByText('Serves Branch 1').first()).toBeVisible()
    const filter = page.getByLabel('Servers of branch')
    await filter.selectOption({ label: 'Servers of Branch 2' })
    const hostTiles = page.getByRole('group', { name: 'RDP host tiles' })
    const tiles = hostTiles.locator('a[href^="/devices/"]', { hasText: 'Serves Branch 2' })
    await expect(tiles).toHaveCount(5)
    await expect(page.getByText('Serves Branch 1')).toHaveCount(0)
    await filter.selectOption({ label: 'Serving no branch' })
    await expect(hostTiles.locator('a[href^="/devices/"]', { hasText: /^HO-SR-RDP/ })).toHaveCount(7)
    await a11yBothThemes(page, 'rdp page serves filter')
    await expectNoOverflow(page, 'rdp page serves filter')
    await expectEnglishOnly(page, 'rdp page')

    await page.goto('/pending')
    await settle(page)
    const only = page.getByRole('checkbox', { name: /Only PCs that use RDP servers of several branches/ })
    await expect(only).toBeVisible()
    // Naming rule and placement note share one column.
    await expect(
      page.getByRole('table', { name: 'Pending devices', exact: true }).getByRole('columnheader', { name: 'Placement', exact: true }),
    ).toBeVisible()
    await only.click()
    await expect(page.getByText('No pending PC uses servers of several branches')).toBeVisible()
    await a11yBothThemes(page, 'pending several-branches filter')
    watch.expectClean()
  })

  test('branch staff see the servers that serve their branch, read-only', async ({ page }) => {
    await apiLogin(page)
    const br1 = await branchId(page, 'BR1')
    const username = `br1staff${Date.now() % 100000}`
    const created = await page.request.post('/api/users', {
      data: {
        username,
        full_name: 'Branch One Staff',
        designation: 'IT',
        role: 'staff',
        password: 'staff-password-1',
        permissions: ['devices.view', 'devices.manage', 'rdp.view'],
        scope: { all: false, branch_ids: [br1], room_ids: [] },
      },
    })
    expect(created.status()).toBe(201)
    const srv = await device(page, 'HO-SR-RDP03')
    await apiLogin(page, username, 'staff-password-1')
    const changed = await page.request.post('/api/auth/change-password', {
      data: { current_password: 'staff-password-1', new_password: 'staff-password-2' },
    })
    expect(changed.status()).toBe(204)
    await apiLogin(page, username, 'staff-password-2')
    const watch = watchPage(page)

    await page.goto('/rdp')
    await settle(page)
    await expect(page.getByRole('group', { name: 'RDP host tiles' }).locator('a[href^="/devices/"]', { hasText: /^HO-SR-RDP0[1-5]/ })).toHaveCount(5)

    await page.goto(`/devices/${srv.id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP03' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('View only', { exact: true })).toBeVisible()
    await expect(page.getByText('It is read-only for you.', { exact: false })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Retire' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: /Edit the branch served by/ })).toHaveCount(0)
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `view-only server (${theme})`)
    }
    await expectEnglishOnly(page, 'view-only server')
    watch.expectClean()
  })
})
