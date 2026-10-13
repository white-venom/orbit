// Remote → Files: Orbit's own file explorer, in demo mode (the fake MeshCentral keeps an in-memory PC per device).
// A super admin opens Files from the Remote menu, confirms it's them, browses with the side pane and the address bar,
// makes a folder, uploads, renames, downloads and deletes (keyboard, right-click menu, toolbar), sees each write and
// the download in the audit log, falls back to MeshCentral's own page, and ends the session. axe light + dark, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const UPLOAD = { name: 'e2e-upload.txt', mimeType: 'text/plain', buffer: Buffer.from('Orbit file explorer e2e\r\n'.repeat(40)) }

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** window.open is recorded instead: the demo link points at a MeshCentral that doesn't exist here. */
async function recordOpens(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { __opened: string[] }
    w.__opened = []
    window.open = ((url?: string | URL) => {
      w.__opened.push(String(url))
      return null
    }) as typeof window.open
  })
}

/** An approved head-office PC that the demo MeshCentral lists online. */
async function onlinePc(page: Page): Promise<{ id: number; hostname: string }> {
  const list = await (await page.request.get('/api/devices', { params: { q: 'HO-R1-PC', limit: 50 } })).json()
  const pc = (list.items as { id: number; hostname: string; online: string; type: string }[]).find(
    (d) => d.type === 'pc' && d.online === 'online',
  )
  expect(pc, 'an online demo PC').toBeTruthy()
  await expect
    .poll(async () => (await (await page.request.get(`/api/devices/${pc!.id}`)).json()).remote.mesh?.online, {
      timeout: 70_000,
      message: 'the demo MeshCentral sync lists the PC online',
    })
    .toBe(true)
  return pc!
}

async function confirmItsMe(page: Page, password: string) {
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await expect(step).toBeVisible()
  await step.getByLabel('Your password').fill(password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(step).toBeHidden()
}

const grid = (page: Page) => page.getByRole('grid')
const row = (page: Page, name: string) => grid(page).getByRole('row').filter({ has: page.getByText(name, { exact: true }) })

test.describe.configure({ mode: 'serial' })

test('the file explorer: browse, new folder, upload, rename, download, delete, audit', async ({ page }) => {
  const watch = watchPage(page)
  watch.allow(/^\/api\/devices\/\d+\/files\/sessions$/, 403) // the first open answers step_up_required
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await recordOpens(page)
  await apiLogin(page)
  await page.context().clearCookies({ name: 'orbit_stepup' })
  const pc = await onlinePc(page)
  await page.goto(`/devices/${pc.id}`)
  await settle(page)

  // Remote → Files opens Orbit's explorer (not MeshCentral's page).
  await page.getByRole('button', { name: /^Remote/ }).click()
  await page.getByRole('menu').getByRole('menuitem', { name: /^Files/ }).click()
  await expect(page).toHaveURL(new RegExp(`/devices/${pc.id}/files$`))
  await confirmItsMe(page, ADMIN.password)
  await expect(page.getByRole('heading', { name: `Files on ${pc.hostname}` })).toBeVisible()
  await expect(page.getByText('Connected', { exact: true })).toBeVisible()
  await expect(row(page, 'Local disk (C:)')).toBeVisible()
  await expect(row(page, 'Local disk (D:)')).toBeVisible()
  const places = page.getByRole('complementary', { name: 'Places' })
  await expect(places.getByRole('button', { name: /Local disk \(C:\)/ })).toBeVisible()
  await bothThemes(page, 'files: this PC')
  await expectEnglishOnly(page, 'files: this PC')

  // Double-click a drive, then the address bar: type a path.
  await row(page, 'Local disk (C:)').dblclick()
  await expect(grid(page)).toHaveAttribute('aria-label', 'Files in C:\\')
  await expect(row(page, 'Users')).toBeVisible()
  await page.getByRole('button', { name: 'Type a path' }).click()
  const pathBox = page.getByRole('textbox', { name: 'Folder path' })
  await pathBox.fill('"c:/Users/"') // pasted with quotes, forward slashes: tidied to C:\Users
  await pathBox.press('Enter')
  await expect(grid(page)).toHaveAttribute('aria-label', 'Files in C:\\Users')
  await expect(row(page, 'Administrator')).toBeVisible()
  await page.getByRole('navigation', { name: 'Folder path' }).getByRole('button', { name: 'C:' }).click()
  await expect(grid(page)).toHaveAttribute('aria-label', 'Files in C:\\')
  await page.getByRole('button', { name: 'Back' }).click()
  await expect(grid(page)).toHaveAttribute('aria-label', 'Files in C:\\Users')

  // A quick folder: some user's Documents.
  await places.getByRole('button', { name: 'Documents', exact: true }).first().click()
  await expect(grid(page)).toHaveAttribute('aria-label', /^Files in C:\\Users\\.+\\Documents$/)
  const docs = (await grid(page).getAttribute('aria-label'))!.replace('Files in ', '')
  await expect(row(page, 'Letter.docx')).toBeVisible()
  await expect(row(page, 'Reports')).toBeVisible()
  await expect(row(page, 'Letter.docx')).toContainText('Word document')

  // New folder.
  await page.getByRole('button', { name: 'New folder' }).click()
  const nf = page.getByRole('dialog', { name: /^New folder in / })
  await nf.getByLabel('Folder name').fill('Reports')
  await expect(nf.getByText('There is already a file or folder with this name here')).toBeVisible()
  await nf.getByLabel('Folder name').fill('E2E folder')
  await nf.getByRole('button', { name: 'Create' }).click()
  await expect(nf).toBeHidden()
  await expect(page.getByRole('status').filter({ hasText: 'Folder “E2E folder” created' })).toBeVisible()
  await expect(row(page, 'E2E folder')).toBeVisible()

  // Upload (the toolbar's file picker, not the folder picker), with progress in the transfers panel.
  const filePicker = page.locator('input[type="file"]:not([webkitdirectory])')
  await filePicker.setInputFiles(UPLOAD)
  const transfers = page.getByRole('list', { name: 'Transfers' })
  await expect(transfers.getByText(`Upload: ${UPLOAD.name}`)).toBeVisible()
  await expect(transfers.getByText('Done').first()).toBeVisible()
  await expect(row(page, UPLOAD.name)).toBeVisible()
  await expect(row(page, UPLOAD.name)).toContainText('1.0 KB')

  // The same name again asks before replacing.
  await filePicker.setInputFiles(UPLOAD)
  const replace = page.getByRole('dialog', { name: `Replace “${UPLOAD.name}”?` })
  await expect(replace).toBeVisible()
  await replace.getByRole('button', { name: 'Cancel' }).click()

  // Rename with F2.
  await row(page, UPLOAD.name).click()
  await page.keyboard.press('F2')
  const rn = page.getByRole('dialog', { name: `Rename ${UPLOAD.name}` })
  await rn.getByLabel('New name').fill('e2e-renamed.txt')
  await rn.getByRole('button', { name: 'Rename' }).click()
  await expect(rn).toBeHidden()
  await expect(row(page, 'e2e-renamed.txt')).toBeVisible()

  // Download from the right-click menu: the browser saves the same bytes.
  await row(page, 'e2e-renamed.txt').click({ button: 'right' })
  const menu = page.getByRole('menu')
  await expect(menu.getByRole('menuitem', { name: 'Rename' })).toBeVisible()
  await bothThemes(page, 'files: right-click menu')
  const saved = page.waitForEvent('download')
  await menu.getByRole('menuitem', { name: 'Download', exact: true }).click()
  const file = await saved
  expect(file.suggestedFilename()).toBe('e2e-renamed.txt')
  const path = await file.path()
  const { readFileSync } = await import('node:fs')
  expect(readFileSync(path).equals(UPLOAD.buffer)).toBe(true)

  // Select two items with Ctrl+click and delete them with the Delete key.
  await row(page, 'E2E folder').click()
  await row(page, 'e2e-renamed.txt').click({ modifiers: ['Control'] })
  await expect(page.getByText(/2 selected/)).toBeVisible()
  await page.keyboard.press('Delete')
  const del = page.getByRole('dialog', { name: 'Delete 2 items from Documents?' })
  await expect(del.getByText('Folders are deleted with everything in them.')).toBeVisible()
  await bothThemes(page, 'files: delete dialog')
  await del.getByRole('button', { name: 'Delete' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Deleted 2 items' })).toBeVisible()
  await expect(row(page, 'E2E folder')).toHaveCount(0)
  await expect(row(page, 'e2e-renamed.txt')).toHaveCount(0)

  await settle(page)
  await bothThemes(page, 'files: documents')
  await screenshot(page, 'files-1440-light')

  // Every write and the download are in the audit log, with the path.
  for (const [action, needle] of [
    ['files.open', ''],
    ['files.mkdir', `${docs}\\E2E folder`],
    ['files.upload', `${docs}\\${UPLOAD.name}`],
    ['files.rename', 'e2e-renamed.txt'],
    ['files.download', `${docs}\\e2e-renamed.txt`],
    ['files.delete', 'E2E folder'],
  ]) {
    const body = await (await page.request.get('/api/audit', { params: { action } })).json()
    expect(body.total, action).toBeGreaterThan(0)
    expect(JSON.stringify(body.items), action).toContain(needle.replace(/\\/g, '\\\\'))
  }

  // The fallback: MeshCentral's own file page.
  await page.getByRole('button', { name: 'Open the basic MeshCentral view' }).click()
  await expect
    .poll(() => page.evaluate(() => (window as unknown as { __opened: string[] }).__opened))
    .toEqual([expect.stringMatching(/^https:\/\/mesh\.orbit:\d+\/sharing\?c=demo-/)])

  // Phone width: the list keeps name and size, places move behind a button.
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(page.getByRole('button', { name: 'Places' })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'Date modified' })).toBeHidden()
  await expect(page.getByRole('columnheader', { name: 'Size' })).toBeVisible()
  await expectNoOverflow(page, 'files 375')
  await expectA11y(page, 'files 375')
  await screenshot(page, 'files-375-light')
  await page.getByRole('button', { name: 'Places' }).click()
  await page.getByRole('dialog', { name: 'Places' }).getByRole('button', { name: 'This PC', exact: true }).click()
  await expect(grid(page)).toHaveAttribute('aria-label', 'Files in This PC')
  await page.setViewportSize({ width: 1440, height: 900 })

  // End the session: the page says so and offers Reconnect.
  await page.getByRole('button', { name: 'End session' }).click()
  await expect(page.getByText('Session ended.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Reconnect' })).toBeVisible()
  watch.expectClean()
})
