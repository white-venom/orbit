// T9: Export to PDF. Opens Export on a few pages, changes sections and fields, waits for the live preview, saves the
// PDF and reads it back (it must be a real PDF with exactly the chosen columns). The dialog at 1440 and 375 px, light
// and dark: no sideways overflow, axe clean.
import { readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectNoOverflow, screenshot, setTheme, settle, watchPage } from './helpers'

async function pdfText(path: string): Promise<{ text: string; pages: number; head: string }> {
  const bytes = new Uint8Array(readFileSync(path))
  const head = new TextDecoder().decode(bytes.slice(0, 5))
  const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs')
  const doc = await pdfjs.getDocument({ data: bytes, useSystemFonts: false, disableFontFace: true, verbosity: 0 }).promise
  const parts: string[] = []
  for (let i = 1; i <= doc.numPages; i++) {
    const page = await doc.getPage(i)
    parts.push((await page.getTextContent()).items.map((it) => ('str' in it ? it.str : '')).join(' '))
  }
  const pages = doc.numPages
  await doc.loadingTask.destroy()
  return { text: parts.join('\n'), pages, head }
}

async function openExport(page: Page) {
  await page.getByTestId('export-button').click()
  const dialog = page.getByTestId('export-dialog')
  await expect(dialog.getByRole('heading', { name: 'Export to PDF' })).toBeVisible()
  return dialog
}

/** The preview has drawn its first page (a canvas with pixels). */
async function previewReady(page: Page) {
  await expect(page.getByTestId('export-preview-page').first()).toHaveCSS('opacity', '1', { timeout: 30_000 })
  await expect(page.getByTestId('export-page-count')).toHaveText(/\d+ pages?/)
}

async function download(page: Page): Promise<string> {
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('export-download').click()])
  expect(dl.suggestedFilename()).toMatch(/^Orbit-[a-z-]+-\d{4}-\d{2}-\d{2}\.pdf$/)
  const path = await dl.path()
  expect(path).toBeTruthy()
  return path as string
}

function field(dialog: ReturnType<Page['getByTestId']>, section: string, label: string) {
  return dialog.getByTestId(`export-section-${section}`).getByRole('checkbox', { name: label, exact: true })
}

// Every page with an export: the dialog opens, its data loads and the preview of the real PDF is drawn, with no
// console errors or failed API calls (the specs call the same APIs as their pages).
const PAGES: { key: string; path: string | ((page: Page) => Promise<string | null>) }[] = [
  { key: 'overview', path: '/' },
  { key: 'placement', path: '/placement' },
  { key: 'pending', path: '/pending' },
  { key: 'rdp', path: '/rdp' },
  { key: 'logins', path: '/logins' },
  { key: 'security', path: '/security' },
  { key: 'alerts', path: '/alerts' },
  { key: 'lines', path: '/lines' },
  { key: 'firewalls', path: '/firewalls' },
  { key: 'networks', path: '/networks' },
  { key: 'network-devices', path: '/network-devices' },
  { key: 'usage', path: '/usage' },
  { key: 'jobs', path: '/control/jobs' },
  {
    key: 'job',
    path: async (page) => {
      const res = await page.request.get('/api/jobs?limit=1')
      const items = ((await res.json()) as { items: { id: number }[] }).items
      return items.length ? `/control/jobs/${items[0].id}` : null
    },
  },
  { key: 'scripts', path: '/control/scripts' },
  { key: 'software', path: '/control/software' },
  { key: 'power-schedules', path: '/control/power' },
  { key: 'messages', path: '/control/messages' },
  { key: 'windows-updates', path: '/control/windows-updates' },
  { key: 'restrictions', path: '/control/restrictions' },
  { key: 'work-hours', path: '/reports/work-hours' },
  { key: 'app-usage', path: '/reports/app-usage' },
  { key: 'copy-paste', path: '/reports/copy-paste' },
  { key: 'compliance', path: '/reports/compliance' },
  { key: 'locations', path: '/admin/locations' },
  { key: 'install-codes', path: '/admin/install-codes' },
  { key: 'staff', path: '/admin/staff' },
  { key: 'categories', path: '/admin/categories' },
  { key: 'agent-updates', path: '/admin/agent-updates' },
  {
    key: 'device (PC)',
    path: async (page) => {
      const res = await page.request.get('/api/devices?type=pc&q=HO-R1-PC0&limit=1')
      return `/devices/${((await res.json()) as { items: { id: number }[] }).items[0].id}`
    },
  },
]

test.describe('Export on every page', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  for (const p of PAGES) {
    test(p.key, async ({ page }) => {
      const watch = watchPage(page)
      await page.setViewportSize({ width: 1440, height: 900 })
      const path = typeof p.path === 'string' ? p.path : await p.path(page)
      test.skip(path === null, 'nothing to open in the demo data')
      await page.goto(path as string)
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible()
      await settle(page)
      const dialog = await openExport(page)
      await previewReady(page)
      await expect(dialog.getByTestId('export-download')).toBeEnabled()
      await screenshot(page, `export-${p.key.replace(/\W+/g, '-')}`)
      await dialog.getByRole('button', { name: 'Cancel' }).click()
      watch.expectClean()
    })
  }
})

test.describe('Export to PDF', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('devices list: pick columns, preview, save, the PDF has exactly those columns', async ({ page }) => {
    const watch = watchPage(page)
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto('/devices?q=HO-R1')
    await expect(page.getByRole('heading', { level: 1, name: 'Devices' })).toBeVisible()
    await settle(page)
    const dialog = await openExport(page)
    // The page's search is the export's filter.
    await expect(dialog.getByLabel('Search')).toHaveValue('HO-R1')
    await previewReady(page)
    await field(dialog, 'devices', 'IP address').click()
    await field(dialog, 'devices', 'Serial').click()
    await dialog.getByRole('radio', { name: 'Landscape' }).click()
    await dialog.getByLabel('Title').fill('Head office PCs')
    await previewReady(page)
    await expect(dialog.getByTestId('export-summary')).toContainText('1 section')
    const pdf = await pdfText(await download(page))
    expect(pdf.head).toBe('%PDF-')
    for (const s of ['Head office PCs', 'Hostname', 'Status', 'Serial', 'HO-R1-PC01', 'Search: “HO-R1”', 'Confidential – internal use', `Page 1 of ${pdf.pages}`])
      expect(pdf.text).toContain(s)
    expect(pdf.text).not.toContain('IP address')
    expect(pdf.text).not.toContain('BR1-')
    await expect(page.getByTestId('export-dialog')).toHaveCount(0)

    // The choice is remembered for the next export of this page.
    const again = await openExport(page)
    await expect(field(again, 'devices', 'IP address')).not.toBeChecked()
    await expect(field(again, 'devices', 'Serial')).toBeChecked()
    await expect(again.getByRole('radio', { name: 'Landscape' })).toHaveAttribute('aria-checked', 'true')
    await again.getByRole('button', { name: 'Cancel' }).click()
    watch.expectClean()
  })

  test('device page: only the picked sections are in the file', async ({ page }) => {
    const watch = watchPage(page)
    const res = await page.request.get('/api/devices?type=rdp_server&q=HO-SR-RDP01&limit=1')
    const id = ((await res.json()) as { items: { id: number }[] }).items[0].id
    await page.goto(`/devices/${id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP01' })).toBeVisible()
    await settle(page)
    const dialog = await openExport(page)
    await previewReady(page)
    await dialog.getByRole('button', { name: 'None', exact: true }).first().click()
    await dialog.getByTestId('export-section-summary').getByRole('checkbox').first().click()
    await dialog.getByTestId('export-section-software').getByRole('checkbox').first().click()
    await expect(dialog.getByTestId('export-summary')).toContainText('2 sections')
    await previewReady(page)
    const pdf = await pdfText(await download(page))
    for (const s of ['HO-SR-RDP01', 'Summary', 'Installed software', 'Windows name']) expect(pdf.text).toContain(s)
    for (const s of ['Open ports', 'Logged-in users', 'Security issues']) expect(pdf.text).not.toContain(s)

    // Each saved PDF is in the audit log: page, sections and rows (never the data).
    const audit = await page.request.get('/api/audit?action=export.pdf&limit=5')
    const items = ((await audit.json()) as { items: { target_id: number | null; detail: Record<string, unknown> }[] }).items
    expect(items[0].detail.page).toBe('device')
    expect(items[0].detail.sections).toEqual(['summary', 'software'])
    expect(items[0].target_id).toBe(id)
    watch.expectClean()
  })

  test('audit log: filters change the rows, then the dialog at 375 / 1440 px in light and dark', async ({ page }) => {
    const watch = watchPage(page)
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto('/admin/audit')
    await expect(page.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible()
    await settle(page)
    let dialog = await openExport(page)
    await dialog.getByLabel('Action contains').fill('auth.login')
    await previewReady(page)
    const pdf = await pdfText(await download(page))
    expect(pdf.text).toContain('Action contains: “auth.login”')
    expect(pdf.text).toContain('Signed in')
    expect(pdf.text).not.toContain('Exported a PDF')

    for (const width of [1440, 375]) {
      await page.setViewportSize({ width, height: width === 375 ? 812 : 900 })
      for (const theme of ['light', 'dark'] as const) {
        await setTheme(page, theme)
        await expect(page.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible()
        await settle(page)
        dialog = await openExport(page)
        if (width === 375) {
          // Phones: options and preview are two tabs.
          await expect(dialog.getByRole('tab', { name: 'Options' })).toHaveAttribute('aria-selected', 'true')
          await expectNoOverflow(page, `export dialog ${width}px ${theme}`)
          await expectA11y(page, `export dialog options (${theme}, ${width}px)`)
          await dialog.getByRole('tab', { name: 'Preview' }).click()
        }
        await previewReady(page)
        await expectA11y(page, `export dialog (${theme}, ${width}px)`)
        await expectNoOverflow(page, `export dialog ${width}px ${theme}`)
        await screenshot(page, `export-dialog-${width}-${theme}`)
        await dialog.getByRole('button', { name: 'Cancel' }).click()
      }
    }
    watch.expectClean()
  })
})
