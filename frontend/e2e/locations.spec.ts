// Locations page end to end: branches and rooms, moving devices, the naming rule,
// CSV import/export, and the delete flows. Everything happens in a throw-away branch
// ("E2E Branch") that the last test deletes again, so other specs see the demo data unchanged.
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
} from './helpers'

const BRANCH = 'E2E Branch'
const RENAMED = 'E2E Branch Renamed'

interface TreeBranch {
  id: number
  name: string
  code: string
  rooms: { id: number; name: string; code: string; total: number }[]
}

async function tree(page: Page): Promise<TreeBranch[]> {
  return (await (await page.request.get('/api/tree')).json()) as TreeBranch[]
}

async function e2eBranch(page: Page): Promise<TreeBranch> {
  const b = (await tree(page)).find((x) => x.code === 'E2E')
  expect(b, 'E2E branch exists').toBeTruthy()
  return b!
}

async function deviceByName(page: Page, hostname: string) {
  const res = (await (await page.request.get(`/api/devices?q=${hostname}&limit=5`)).json()) as {
    items: { id: number; hostname: string; room_name: string | null; type: string }[]
  }
  return res.items.find((d) => d.hostname === hostname)!
}

const toast = (page: Page, text: string | RegExp) => page.getByRole('status').filter({ hasText: text })
const treeItem = (page: Page, name: RegExp) => page.getByRole('tree', { name: 'Branches and rooms' }).getByRole('treeitem', { name })

test.describe.configure({ mode: 'serial' })

test.describe('locations', () => {
  test('create a branch and rooms, rename, move devices, place by name, delete an empty room', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/branches$/, 409) // the duplicate code check below
    await apiLogin(page)
    await page.goto('/admin/locations')
    await settle(page)
    await expect(page.getByRole('heading', { level: 1, name: 'Locations' })).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Locations' })).toBeVisible()

    // Add a branch (with validation first)
    await page.getByRole('button', { name: 'Add branch' }).click()
    let dialog = page.getByRole('dialog', { name: 'Add branch' })
    await dialog.getByRole('button', { name: 'Add branch' }).click()
    await expect(dialog.getByText('Name is required')).toBeVisible()
    await dialog.getByLabel('Branch name').fill(BRANCH)
    await dialog.getByLabel('Short code').fill('HO')
    await dialog.getByRole('button', { name: 'Add branch' }).click()
    await expect(dialog.getByText('Another branch already uses this code')).toBeVisible()
    await dialog.getByLabel('Short code').fill('e2e')
    await dialog.getByRole('button', { name: 'Add branch' }).click()
    await expect(toast(page, `Branch ${BRANCH} added`)).toBeVisible()
    await expect(dialog).toBeHidden()
    await expect(treeItem(page, new RegExp(`^${BRANCH}`))).toHaveAttribute('aria-selected', 'true')

    // Two rooms
    for (const [name, code] of [
      ['Front', 'r1'],
      ['Back', 'R2'],
    ]) {
      await treeItem(page, new RegExp(`^${BRANCH}`)).click()
      await page.getByRole('button', { name: 'Add room' }).click()
      dialog = page.getByRole('dialog', { name: `Add room to ${BRANCH}` })
      await dialog.getByLabel('Room name').fill(name)
      await dialog.getByLabel('Room code').fill(code)
      await dialog.getByRole('button', { name: 'Add room' }).click()
      await expect(toast(page, `Room ${name} added`)).toBeVisible()
      await expect(treeItem(page, new RegExp(`^${name}`))).toHaveAttribute('aria-selected', 'true')
    }

    // Rename the branch
    await treeItem(page, new RegExp(`^${BRANCH}`)).click()
    await page.getByRole('button', { name: 'Edit branch' }).click()
    dialog = page.getByRole('dialog', { name: `Edit ${BRANCH}` })
    await dialog.getByLabel('Branch name').fill(RENAMED)
    await dialog.getByRole('button', { name: 'Save changes' }).click()
    await expect(toast(page, `${RENAMED} saved`)).toBeVisible()
    await expect(page.getByRole('list', { name: `Rooms in ${RENAMED}` })).toContainText('Front')

    // Three agentless devices in Front, all named for Back (R2). The switches are moved by hand, the printer by name.
    const b = await e2eBranch(page)
    const front = b.rooms.find((r) => r.code === 'R1')!
    for (const [hostname, type, ip] of [
      ['E2E-R2-SW01', 'switch', '10.99.0.1'],
      ['E2E-R2-SW02', 'switch', '10.99.0.2'],
      ['E2E-R2-PRN01', 'other', '10.99.0.3'],
    ]) {
      const res = await page.request.post('/api/devices', { data: { hostname, type, ip, room_id: front.id } })
      expect(res.status(), hostname).toBe(201)
    }
    await page.reload()
    await settle(page)
    await treeItem(page, /^Front/).click()
    const table = page.getByRole('table', { name: `Devices in ${RENAMED} → Front` })
    await expect(table.locator('tbody tr')).toHaveCount(3)

    // Bulk move two switches to Back; the confirm text names the target
    await page.getByRole('checkbox', { name: 'Select E2E-R2-SW01' }).check()
    await page.getByRole('checkbox', { name: 'Select E2E-R2-SW02' }).check()
    await expect(page.getByText('2 selected')).toBeVisible()
    await page.getByRole('button', { name: 'Move to room…' }).click()
    dialog = page.getByRole('dialog', { name: 'Move 2 devices' })
    await dialog.getByLabel('Move to room').selectOption({ label: `${RENAMED} → Back (R2)` })
    await expect(dialog.getByText(`Move 2 devices to ${RENAMED} → Back?`)).toBeVisible()
    await expectA11y(page, 'move dialog')
    await dialog.getByRole('button', { name: 'Move 2 devices' }).click()
    await expect(toast(page, `2 devices moved to ${RENAMED} → Back`)).toBeVisible()
    await expect(table.locator('tbody tr')).toHaveCount(1)

    // Change the printer's type
    await page.getByRole('checkbox', { name: 'Select E2E-R2-PRN01' }).check()
    await page.getByRole('button', { name: 'Change type…' }).click()
    dialog = page.getByRole('dialog', { name: 'Change type of 1 device' })
    await dialog.getByLabel('New type').selectOption('printer')
    await expect(dialog.getByText('Change 1 device to Printer?')).toBeVisible()
    await dialog.getByRole('button', { name: 'Change type' }).click()
    await expect(toast(page, '1 device changed to Printer')).toBeVisible()
    expect((await deviceByName(page, 'E2E-R2-PRN01')).type).toBe('printer')

    // Rename a device and add a note
    await page.getByRole('button', { name: 'Rename E2E-R2-PRN01' }).click()
    dialog = page.getByRole('dialog', { name: 'Rename E2E-R2-PRN01' })
    await expect(dialog.getByText('Naming rule: branch E2E, room R2')).toBeVisible()
    await dialog.getByLabel('Notes').fill('Laser printer, reception')
    await dialog.getByRole('button', { name: 'Save changes' }).click()
    await expect(toast(page, 'E2E-R2-PRN01 saved')).toBeVisible()

    // Place by name: preview first, then apply
    await treeItem(page, /^All devices/).click()
    await page.getByRole('button', { name: 'Place devices by name' }).click()
    dialog = page.getByRole('dialog', { name: 'Place devices by name' })
    const moves = dialog.getByRole('table', { name: 'Devices that will move' })
    await expect(moves.locator('tbody tr')).toHaveCount(1)
    await expect(moves.locator('tbody tr').first()).toContainText('E2E-R2-PRN01')
    await expect(moves.locator('tbody tr').first()).toContainText(`${RENAMED} → Back`)
    await expectA11y(page, 'place by name dialog')
    await dialog.getByRole('button', { name: 'Move 1 device' }).click()
    await expect(toast(page, '1 device moved by name')).toBeVisible()
    expect((await deviceByName(page, 'E2E-R2-PRN01')).room_name).toBe('Back')

    // Front is now empty: delete it
    await treeItem(page, new RegExp(`^${RENAMED}`)).click()
    await treeItem(page, /^Front/).click()
    await page.getByRole('button', { name: 'Delete room', exact: true }).click()
    dialog = page.getByRole('dialog', { name: `Delete room ${RENAMED} → Front?` })
    await expect(dialog.getByText('The room is empty.')).toBeVisible()
    await dialog.getByRole('button', { name: 'Delete room' }).click()
    await expect(toast(page, 'Room Front deleted')).toBeVisible()
    await expect(treeItem(page, /^Front/)).toHaveCount(0)

    const audit = (await (await page.request.get('/api/audit?action=device&limit=50')).json()) as { items: { action: string }[] }
    const actions = new Set(audit.items.map((a) => a.action))
    for (const a of ['device.bulk_update', 'device.place_by_name', 'device.update']) expect(actions.has(a), a).toBe(true)
    watch.expectClean()
  })

  test('CSV: download the layout, preview an import, apply it', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    const b = await e2eBranch(page)
    const res = await page.request.post('/api/rooms', { data: { branch_id: b.id, name: 'Store', code: 'R3' } })
    expect(res.status()).toBe(201)
    await page.goto('/admin/locations')
    await settle(page)

    // Download
    const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'Download CSV' }).click()])
    expect(download.suggestedFilename()).toMatch(/^orbit-layout-\d{4}-\d{2}-\d{2}\.csv$/)
    const body = await (await download.createReadStream()).toArray()
    const text = Buffer.concat(body).toString('utf8')
    expect(text).toContain('hostname,branch_code,room_code,type,ip,notes')
    expect(text).toContain('E2E-R2-PRN01,E2E,R2,printer,10.99.0.3,"Laser printer, reception"')

    // Import: one move, one notes update, two errors
    await page.getByRole('button', { name: 'Import CSV' }).click()
    const dialog = page.getByRole('dialog', { name: 'Import layout from CSV' })
    await dialog.getByRole('button', { name: 'Preview' }).click()
    await expect(dialog.getByText('Choose a CSV file or paste the rows first')).toBeVisible()
    await dialog
      .getByLabel('Or paste the rows')
      .fill(
        [
          'hostname,branch_code,room_code,type,notes',
          'E2E-R2-SW01,E2E,R3,switch,',
          'E2E-R2-SW02,E2E,R9,,',
          'E2E-R2-PRN01,E2E,R2,printer,Moved to the back desk',
          'NOT-A-DEVICE,E2E,R2,,',
        ].join('\n'),
      )
    await expectA11y(page, 'import dialog')
    await dialog.getByRole('button', { name: 'Preview' }).click()
    const check = page.getByRole('dialog', { name: 'Check the import' })
    await expect(check.getByText('1 will move')).toBeVisible()
    await expect(check.getByText('1 will update')).toBeVisible()
    await expect(check.getByText('2 errors')).toBeVisible()
    const preview = check.getByRole('table', { name: 'Import preview' })
    await expect(preview.locator('tbody tr', { hasText: 'E2E-R2-SW01' })).toContainText(`from ${RENAMED} → Back to ${RENAMED} → Store`)
    await expect(preview.locator('tbody tr', { hasText: 'E2E-R2-SW02' })).toContainText("has no room with code 'R9'")
    await expect(preview.locator('tbody tr', { hasText: 'NOT-A-DEVICE' })).toContainText('No approved device has this hostname')
    await expectA11y(page, 'import preview')
    await screenshot(page, 'locations-import-preview-1440-light')
    // Preview changed nothing
    expect((await deviceByName(page, 'E2E-R2-SW01')).room_name).toBe('Back')

    await check.getByRole('button', { name: 'Apply 2 changes' }).click()
    await expect(toast(page, 'Layout imported: 1 moved, 1 updated, 2 rows skipped')).toBeVisible()
    expect((await deviceByName(page, 'E2E-R2-SW01')).room_name).toBe('Store')
    const prn = await deviceByName(page, 'E2E-R2-PRN01')
    const detail = (await (await page.request.get(`/api/devices/${prn.id}`)).json()) as { notes: string }
    expect(detail.notes).toBe('Moved to the back desk')
    watch.expectClean()
  })

  test('accessibility, phone width, then delete the branch', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/admin/locations')
    await settle(page)
    await treeItem(page, new RegExp(`^${RENAMED}`)).click()
    await settle(page)
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `locations (${theme})`)
      await expectEnglishOnly(page, `locations (${theme})`)
      await expectNoOverflow(page, `locations 1440 (${theme})`)
      await screenshot(page, `locations-1440-${theme}`)
      // The delete dialog of a branch that still has devices
      await page.getByRole('button', { name: 'Delete branch', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: `Delete branch ${RENAMED}?` })
      await expect(dialog.getByText(`${RENAMED} still has 3 devices`)).toBeVisible()
      await expect(dialog.getByRole('button', { name: 'Delete branch' })).toBeDisabled()
      await expect(dialog.getByText('Move everything to…')).toBeVisible()
      await expectA11y(page, `delete branch dialog (${theme})`)
      await page.keyboard.press('Escape')
      await expect(dialog).toBeHidden()
    }
    await setTheme(page, 'light')

    await page.setViewportSize({ width: 375, height: 800 })
    await page.reload()
    await settle(page)
    await expectNoOverflow(page, 'locations 375')
    await expectA11y(page, 'locations 375')
    await screenshot(page, 'locations-375-light')
    await page.setViewportSize({ width: 1440, height: 900 })

    // Clean up: retire the test devices, then delete the branch and its empty rooms from the UI
    for (const h of ['E2E-R2-SW01', 'E2E-R2-SW02', 'E2E-R2-PRN01']) {
      const d = await deviceByName(page, h)
      expect((await page.request.delete(`/api/devices/${d.id}`)).status()).toBe(204)
    }
    await page.reload()
    await settle(page)
    await treeItem(page, new RegExp(`^${RENAMED}`)).click()
    await page.getByRole('button', { name: 'Delete branch', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: `Delete branch ${RENAMED}?` })
    await expect(dialog.getByText(/and its 2 empty rooms \(Back, Store\) will be deleted/)).toBeVisible()
    await dialog.getByRole('button', { name: 'Delete branch' }).click()
    await expect(toast(page, `Branch ${RENAMED} deleted`)).toBeVisible()
    await expect(treeItem(page, new RegExp(`^${RENAMED}`))).toHaveCount(0)
    expect((await tree(page)).some((x) => x.code === 'E2E')).toBe(false)
    watch.expectClean()
  })
})
