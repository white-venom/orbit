// Control → Scripts, Software and Jobs (Phase 2 step 5), demo mode with the stand-in MeshCentral: run a library
// script on two servers through the device picker and "confirm it's you", follow the job until both are done,
// read a device's output; the software page with its upload and install dialogs. axe in light and dark, 375 px,
// English only.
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
  await settle(page)
  await expectNoOverflow(page, `${label} 375px`)
  await expectA11y(page, `${label} 375px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

test.describe('scripts, software and jobs', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('run a library script on two servers and read the results', async ({ page }) => {
    // A PC that is off waits; the demo MeshCentral list refreshes every minute, so allow for one round.
    test.setTimeout(240_000)
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Scripts' }).click()
    await expect(page).toHaveURL(/\/control\/scripts$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Scripts' })).toBeVisible()
    await settle(page)
    const library = page.getByRole('table', { name: 'Script library' })
    await expect(library.getByRole('row', { name: /Show free disk space/ })).toBeVisible()
    await bothThemes(page, 'scripts page')
    await expectEnglishOnly(page, 'scripts page')

    // The editor (super admin) opens with the script as it is.
    await library.getByRole('button', { name: 'Edit Show free disk space' }).click()
    const editor = page.getByRole('dialog', { name: 'Edit Show free disk space' })
    await expect(editor.getByLabel('Script')).toHaveValue(/Get-CimInstance Win32_LogicalDisk/)
    await expect(editor.getByText('Saving a change makes version 2', { exact: false })).toBeVisible()
    await bothThemes(page, 'script editor')
    await editor.getByRole('button', { name: 'Cancel' }).click()

    // ---- run it on the two demo servers
    await library.getByRole('button', { name: 'Run Show free disk space on devices' }).click()
    const dlg = page.getByRole('dialog', { name: 'Run Show free disk space' })
    await expect(dlg.getByText('Runs as SYSTEM.', { exact: true })).toBeVisible()
    await dlg.getByRole('button', { name: /^Run$/ }).click()
    await expect(dlg.getByRole('alert')).toHaveText('Pick at least one device')
    await dlg.getByLabel('Device type').selectOption('server')
    await expect(dlg.getByRole('group', { name: 'Devices' }).getByRole('checkbox')).toHaveCount(2)
    await dlg.getByRole('button', { name: 'Select all shown' }).click()
    await expect(dlg.getByText('2 devices selected')).toBeVisible()
    await expect(dlg.getByRole('alert')).toHaveCount(0)
    await expect(dlg.getByText('2 devices · runs as SYSTEM · PowerShell · stops after 1 min')).toBeVisible()
    await bothThemes(page, 'run dialog')
    await screenshot(page, 'scripts-run-dialog-1440-light')

    watch.allow(/^\/api\/scripts\/\d+\/run$/, 403) // "confirm it's you" first
    await dlg.getByRole('button', { name: 'Run on 2 devices' }).click()
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()

    // ---- the job page follows the job until both servers are done
    await expect(page).toHaveURL(/\/control\/jobs\/\d+$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Script: Show free disk space (v1)' })).toBeVisible()
    const devices = page.getByRole('table', { name: 'Result on each device' })
    await expect(devices.getByRole('row')).toHaveCount(3) // header + 2
    await expect(devices.getByText('Done', { exact: true })).toHaveCount(2, { timeout: 150_000 })
    await expect(page.getByText('2 done', { exact: true }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: /Cancel job/ })).toHaveCount(0)

    await devices.getByRole('button', { name: 'Show the output from HO-SR-FS01' }).click()
    const out = page.getByRole('dialog', { name: 'Output from HO-SR-FS01' })
    await expect(out.getByText('(demo) ran: Get-CimInstance', { exact: false })).toBeVisible()
    await bothThemes(page, 'output dialog')
    await page.keyboard.press('Escape')
    await expect(out).toHaveCount(0)

    // The script that ran is on the job page too (a later edit never changes it).
    await page.getByText('The script that ran').click()
    await expect(page.getByLabel('The script that ran')).toContainText('Win32_LogicalDisk')
    await bothThemes(page, 'job page')
    await expectEnglishOnly(page, 'job page')
    await screenshot(page, 'job-detail-1440-light')
    await at375(page, 'job page')

    // ---- the list shows the job with its progress
    await page.getByRole('link', { name: 'All jobs' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Jobs' })).toBeVisible()
    const jobs = page.getByRole('table', { name: 'Control jobs' })
    const row = jobs.getByRole('row', { name: /Script: Show free disk space/ }).first()
    await expect(row).toContainText('2 done')
    await expect(row).toContainText('Done')
    await page.getByLabel('Kind').selectOption('software.install')
    await expect(jobs.getByRole('row', { name: /Script: Show free disk space/ })).toHaveCount(0)
    await page.getByLabel('Kind').selectOption('')
    await bothThemes(page, 'jobs page')
    await at375(page, 'jobs page')

    // Other pages link to the jobs of one device.
    const found = await page.request.get('/api/devices', { params: { q: 'HO-SR-FS01', type: 'server' } })
    const fs01 = ((await found.json()) as { items: { id: number }[] }).items[0].id
    await page.goto(`/control/jobs?device_id=${fs01}`)
    await expect(page.getByText(/Only jobs that include (\S.* \()?HO-SR-FS01\)? are shown\./)).toBeVisible() // the name, not the id
    await expect(jobs.getByRole('row', { name: /Script: Show free disk space/ })).toHaveCount(1)
    await page.getByRole('button', { name: 'Show all jobs' }).click()
    await expect(page).toHaveURL(/\/control\/jobs$/)

    // Audit: one entry per server with the script's version and hash.
    const audit = await page.request.get('/api/audit', { params: { action: 'script.run' } })
    const entries = ((await audit.json()) as { items: { detail: { script: { version: number; sha256: string } } }[] }).items
    expect(entries.length).toBeGreaterThanOrEqual(2)
    expect(entries[0].detail.script.version).toBe(1)
    expect(entries[0].detail.script.sha256).toMatch(/^[0-9a-f]{64}$/)
    watch.expectClean()
  })

  test('software page: upload and install dialogs', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/control/software')
    await expect(page.getByRole('heading', { level: 1, name: 'Software' })).toBeVisible()
    await settle(page)
    const library = page.getByRole('table', { name: 'Software library' })
    const demo = library.getByRole('row', { name: /7-Zip/ })
    await expect(demo).toContainText('24.08')
    await expect(demo).toContainText('File missing') // the demo package has no file
    await bothThemes(page, 'software page')
    await expectEnglishOnly(page, 'software page')

    // ---- upload dialog: checks before anything is sent
    await page.getByRole('button', { name: 'Upload installer' }).click()
    const up = page.getByRole('dialog', { name: 'Upload an installer' })
    await up.getByRole('button', { name: 'Upload' }).click()
    await expect(up.getByText('Choose an installer file (.msi or .exe)')).toBeVisible()
    await up.getByLabel('Installer file').setInputFiles({ name: 'npp.8.6.Installer.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('MZ demo') })
    await expect(up.getByLabel('Type')).toHaveValue('exe')
    await expect(up.getByLabel('Name')).toHaveValue('npp.8.6.Installer')
    await up.getByLabel('Version').fill('8.6')
    await up.getByRole('button', { name: 'Upload' }).click()
    await expect(up.getByText('An EXE needs its silent-install arguments', { exact: false })).toBeVisible()
    await bothThemes(page, 'upload dialog')
    await screenshot(page, 'software-upload-dialog-1440-light')
    await up.getByRole('button', { name: 'Cancel' }).click()
    await expect(up).toHaveCount(0)

    // ---- install dialog with the device picker
    await library.getByRole('button', { name: 'Install 7-Zip 24.08 on devices' }).click()
    const inst = page.getByRole('dialog', { name: 'Install 7-Zip 24.08' })
    await expect(inst.getByText('File missing', { exact: false })).toBeVisible()
    await inst.getByLabel('Find by name').fill('HO-R2-PC0')
    await inst.getByRole('button', { name: 'Select all shown' }).click()
    await expect(inst.getByText(/^\d+ devices selected/)).toBeVisible()
    await expect(inst.getByText('installs silently as SYSTEM (msiexec /i … /qn /norestart)', { exact: false })).toBeVisible()
    await bothThemes(page, 'install dialog')
    await inst.getByRole('button', { name: 'Cancel' }).click()

    await at375(page, 'software page')
    watch.expectClean()
  })
})
