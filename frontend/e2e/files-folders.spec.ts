// Remote → Files, folders: in demo mode (the fake MeshCentral keeps an in-memory PC per device) a super admin uploads
// a folder with the folder picker (and again: "Skip existing", then "Replace all"), drops a folder on the list, and
// downloads a pick of folders and files as one .zip (a file that is "open in a program" goes to _skipped.txt). Both
// show up in the audit log. axe light + dark, 375 px and 1440 px, keyboard (the right-click menu by Shift+F10).
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, ADMIN, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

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

const grid = (page: Page) => page.getByRole('grid')
const row = (page: Page, name: string) => grid(page).getByRole('row').filter({ has: page.getByText(name, { exact: true }) })
const transfers = (page: Page) => page.getByRole('list', { name: 'Transfers' })

/** A folder on disk for the folder picker: e2e-folder/{a.txt, sub/b.txt}. */
function makeFolder(): { root: string; folder: string } {
  const root = mkdtempSync(join(tmpdir(), 'orbit-e2e-'))
  const folder = join(root, 'e2e-folder')
  mkdirSync(join(folder, 'sub'), { recursive: true })
  writeFileSync(join(folder, 'a.txt'), 'Folder upload a\r\n'.repeat(20))
  writeFileSync(join(folder, 'sub', 'b.txt'), 'Folder upload b\r\n'.repeat(10))
  return { root, folder }
}

/** Drops a folder on the list the way a browser does (DataTransfer items with FileSystemEntry objects). */
async function dropFolder(page: Page) {
  await page.evaluate(() => {
    type Entry = Record<string, unknown>
    const target = document.querySelector('section[aria-label^="Content of"]')!
    const file = new File(['dropped file\r\n'], 'x.txt', { type: 'text/plain' })
    const fileEntry: Entry = { isFile: true, isDirectory: false, name: 'x.txt', file: (ok: (f: File) => void) => ok(file) }
    const dir = (name: string, children: Entry[]): Entry => ({
      isFile: false,
      isDirectory: true,
      name,
      createReader: () => {
        let given = false
        return {
          readEntries: (ok: (e: Entry[]) => void) => {
            ok(given ? [] : children)
            given = true
          },
        }
      },
    })
    const top = dir('dropped', [fileEntry, dir('empty', [])])
    const dataTransfer = { types: ['Files'], items: [{ kind: 'file', webkitGetAsEntry: () => top }], files: [], dropEffect: 'none' }
    for (const type of ['dragenter', 'dragover', 'drop']) {
      const ev = new Event(type, { bubbles: true, cancelable: true })
      Object.defineProperty(ev, 'dataTransfer', { value: dataTransfer })
      target.dispatchEvent(ev)
    }
  })
}

test.describe.configure({ mode: 'serial' })

test('folders: upload a folder (skip / replace), drop a folder, download as .zip, audit', async ({ page }) => {
  const watch = watchPage(page)
  watch.allow(/^\/api\/devices\/\d+\/files\/sessions$/, 403) // the first open answers step_up_required
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await apiLogin(page)
  await page.context().clearCookies({ name: 'orbit_stepup' })
  const pc = await onlinePc(page)
  await page.goto(`/devices/${pc.id}/files`)
  const step = page.getByRole('dialog', { name: "Confirm it's you" })
  await step.getByLabel('Your password').fill(ADMIN.password)
  await step.getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByText('Connected', { exact: true })).toBeVisible()

  // The toolbar has the folder actions; at the drive list they wait for a folder.
  await expect(page.getByRole('button', { name: 'Upload folder' })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Download as .zip' })).toBeDisabled()
  const places = page.getByRole('complementary', { name: 'Places' })
  await places.getByRole('button', { name: 'Documents', exact: true }).first().click()
  await expect(grid(page)).toHaveAttribute('aria-label', /^Files in C:\\Users\\.+\\Documents$/)
  const docs = (await grid(page).getAttribute('aria-label'))!.replace('Files in ', '')
  await expect(row(page, 'Letter.docx')).toBeVisible()

  // Upload folder: the tree is made on the PC, one row in the transfers panel with the files and bytes.
  const { root, folder } = makeFolder()
  try {
    const folderPicker = page.locator('input[webkitdirectory]')
    await expect(page.getByRole('button', { name: 'Upload folder' })).toBeEnabled()
    await folderPicker.setInputFiles(folder)
    await expect(transfers(page).getByText('Upload folder: e2e-folder')).toBeVisible()
    await expect(transfers(page).getByText(/^2 files, .+ to /)).toBeVisible()
    await expect(row(page, 'e2e-folder')).toBeVisible()
    await row(page, 'e2e-folder').dblclick()
    await expect(row(page, 'a.txt')).toBeVisible()
    await expect(row(page, 'sub')).toBeVisible()
    await page.getByRole('button', { name: 'Back' }).click()
    await expect(grid(page)).toHaveAttribute('aria-label', `Files in ${docs}`)

    // The same folder again: asked once. Skip existing leaves both out.
    await page.getByRole('button', { name: 'Clear finished' }).click()
    await folderPicker.setInputFiles(folder)
    const ask = page.getByRole('dialog', { name: '2 files are already on the PC' })
    await expect(ask).toBeVisible()
    await expect(ask.getByText('e2e-folder/a.txt')).toBeVisible()
    await bothThemes(page, 'folders: already there')
    await ask.getByRole('button', { name: 'Skip existing' }).click()
    await expect(transfers(page).getByText('2 already there, left out')).toBeVisible()
    // Replace all sends them again.
    await page.getByRole('button', { name: 'Clear finished' }).click()
    await folderPicker.setInputFiles(folder)
    await page.getByRole('dialog', { name: '2 files are already on the PC' }).getByRole('button', { name: 'Replace all' }).click()
    await expect(transfers(page).getByText(/^2 files, .+ to /)).toBeVisible()
  } finally {
    rmSync(root, { recursive: true, force: true })
  }

  // Drop a folder (with an empty folder in it) on the list.
  await dropFolder(page)
  await expect(transfers(page).getByText('Upload folder: dropped')).toBeVisible()
  await expect(row(page, 'dropped')).toBeVisible()
  await row(page, 'dropped').dblclick()
  await expect(row(page, 'x.txt')).toBeVisible()
  await expect(row(page, 'empty')).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()
  await expect(grid(page)).toHaveAttribute('aria-label', `Files in ${docs}`)

  // Download as .zip from the keyboard's context menu: a folder, a file and a file "open in a program".
  await page.getByRole('button', { name: 'Clear finished' }).click()
  await row(page, 'e2e-folder').click()
  await row(page, 'Letter.docx').click({ modifiers: ['Control'] })
  await row(page, '~$Letter.docx').click({ modifiers: ['Control'] })
  await expect(page.getByText(/3 selected/)).toBeVisible()
  await page.keyboard.press('Shift+F10')
  const menu = page.getByRole('menu')
  await expect(menu.getByRole('menuitem', { name: 'Download as .zip' })).toBeVisible()
  await bothThemes(page, 'folders: menu')
  const saved = page.waitForEvent('download')
  await menu.getByRole('menuitem', { name: 'Download as .zip' }).click()
  const zip = await saved
  expect(zip.suggestedFilename()).toBe('Documents.zip')
  const bytes = readFileSync((await zip.path())!)
  expect(bytes.subarray(0, 2).toString()).toBe('PK')
  const text = bytes.toString('latin1')
  for (const name of ['e2e-folder/', 'e2e-folder/a.txt', 'e2e-folder/sub/b.txt', 'Letter.docx', '_skipped.txt'])
    expect(text, name).toContain(name)
  expect(text).toContain('PK\u0005\u0006') // the end of the .zip's directory: the whole .zip came
  await expect(transfers(page).getByText('Download .zip: Documents.zip')).toBeVisible()
  await expect(transfers(page).getByText('1 could not be read: see _skipped.txt in the .zip')).toBeVisible()

  // One folder from the toolbar: named after it.
  await row(page, 'dropped').click()
  const one = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download as .zip' }).click()
  expect((await one).suggestedFilename()).toBe('dropped.zip')

  await settle(page)
  await bothThemes(page, 'folders: documents')
  await expectEnglishOnly(page, 'folders: documents')
  await screenshot(page, 'files-folders-1440-light')

  // The audit log: one entry per folder operation, with the file count and size.
  const audit = async (action: string) => (await (await page.request.get('/api/audit', { params: { action } })).json()).items
  const ups = (await audit('files.upload_folder')) as { detail?: Record<string, unknown> }[]
  expect(ups.length).toBeGreaterThanOrEqual(4)
  expect(JSON.stringify(ups)).toContain('e2e-folder')
  expect(JSON.stringify(ups)).toContain('dropped')
  const zips = await audit('files.download_zip')
  expect(zips.length).toBeGreaterThanOrEqual(2)
  expect(JSON.stringify(zips)).toContain('Documents.zip')
  expect(JSON.stringify(zips)).toContain('~$Letter.docx')

  // Phone width: the toolbar wraps, nothing scrolls sideways.
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(page.getByRole('button', { name: 'Upload folder' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Download as .zip' })).toBeVisible()
  await expectNoOverflow(page, 'folders 375')
  await expectA11y(page, 'folders 375')
  await screenshot(page, 'files-folders-375-light')
  await page.setViewportSize({ width: 1440, height: 900 })

  // Tidy up the demo PC for the other specs.
  await row(page, 'e2e-folder').click()
  await row(page, 'dropped').click({ modifiers: ['Control'] })
  await page.keyboard.press('Delete')
  await page.getByRole('dialog', { name: /^Delete 2 items/ }).getByRole('button', { name: 'Delete' }).click()
  await expect(row(page, 'e2e-folder')).toHaveCount(0)
  watch.expectClean()
})
