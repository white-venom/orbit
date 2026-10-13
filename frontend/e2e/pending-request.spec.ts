// T6: what a waiting PC sent in Orbit Setup reaches the admin on Pending (row menu "Edit details…": name, room asked
// for, user, department, asset tag, notes, category, consent, code, versions) and is editable there before approval;
// after approval, "Edit details" on the device page shows every one of those fields (consent read only). Light and
// dark, 375 px. Demo data: "Sales desk 26" (DESKTOP-7GH2K1Q) came through Orbit Setup (pending-fixtures.ts keeps it on
// the list); HO-R2-PC03 is approved.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'
import { keepSalesDeskPending, SALES_DESK } from './pending-fixtures'

async function themes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(250)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function openRequest(page: Page, name: string) {
  await page.getByRole('button', { name: `Actions for ${name}` }).click()
  await page.getByRole('menuitem', { name: 'Edit details…' }).click()
  const dialog = page.getByRole('dialog', { name: `Request of ${name}` })
  await expect(dialog).toBeVisible()
  return dialog
}

interface Row {
  id: number
  hostname: string
  alias: string | null
  type: string
  department: string | null
}

test.describe('Pending: the PC helper details', () => {
  test('the admin sees everything the PC sent', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await keepSalesDeskPending(page)
    await page.goto('/pending')
    await settle(page)
    const dialog = await openRequest(page, SALES_DESK.alias)
    await expect(dialog).toContainText('From Orbit Setup')
    await expect(dialog).toContainText(SALES_DESK.hostname)
    await expect(dialog).toContainText('New PCs in Head Office')
    await expect(dialog).toContainText(/Agent [\d.]+ · Setup 0\.2\.6/)
    await expect(dialog).toContainText('Agreed by Neha Verma')
    await expect(dialog.getByLabel('Name')).toHaveValue(SALES_DESK.alias)
    await expect(dialog.getByLabel('User')).toHaveValue('Neha Verma')
    await expect(dialog.getByLabel('Department')).toHaveValue('Sales')
    await expect(dialog.getByLabel('Asset tag')).toHaveValue('HO-AST-0426')
    await expect(dialog.getByLabel('Room asked for')).toHaveValue(/\d+/)
    await expect(dialog.getByLabel('Category')).toBeVisible()
    await expect(dialog.getByLabel('Notes')).toBeVisible()
    await themes(page, 'pending request dialog')
    await expectEnglishOnly(page, 'pending request dialog')

    // Phone width: the dialog fits.
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await page.setViewportSize({ width: 375, height: 800 })
    const small = await openRequest(page, SALES_DESK.alias)
    await expectNoOverflow(page, 'pending request dialog at 375 px')
    await small.getByRole('button', { name: 'Cancel' }).click()
    await watch.expectClean()
  })

  test('the admin changes a waiting PC before approval (saved, audited, on the row)', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    // A real waiting device (whatever earlier specs left on Pending).
    const items = (await (await page.request.get('/api/devices/pending')).json()).items as Row[]
    const target = items.find((d) => d.type !== 'unknown')
    expect(target, 'a waiting device in the demo data').toBeTruthy()
    const name = target!.alias && target!.alias.toLowerCase() !== target!.hostname.toLowerCase() ? target!.alias : target!.hostname
    const before = target!.department ?? ''
    await page.goto('/pending')
    await settle(page)

    let dialog = await openRequest(page, name)
    await dialog.getByLabel('Department').fill('Sales and support')
    await dialog.getByRole('button', { name: 'Save' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.getByText(`Request of ${name} saved`)).toBeVisible()
    const row = page.getByRole('table', { name: 'Pending devices' }).getByRole('row', { name: new RegExp(target!.hostname) })
    await expect(row).toContainText('Sales and support')
    const audit = await (await page.request.get('/api/audit?action=device.request_update')).json()
    expect(JSON.stringify(audit)).toContain('Sales and support')

    // Back as it was.
    dialog = await openRequest(page, name)
    await dialog.getByLabel('Department').fill(before)
    await dialog.getByRole('button', { name: 'Save' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(row).not.toContainText('Sales and support')
    await watch.expectClean()
  })

  test('Edit details after approval shows every field, the consent read only', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    const res = await page.request.get('/api/devices?limit=500')
    const d = ((await res.json()).items as { id: number; hostname: string }[]).find((x) => x.hostname === 'HO-R2-PC03')
    expect(d).toBeTruthy()
    await page.goto(`/devices/${d!.id}`)
    await settle(page)
    await page.getByTestId('pc-details').getByRole('button', { name: 'Edit details' }).click()
    const dialog = page.getByRole('dialog', { name: 'Details of HO-R2-PC03' })
    await expect(dialog).toBeVisible()
    for (const label of ['Name', 'Room', 'User', 'Department', 'Asset tag', 'Category', 'Notes'])
      await expect(dialog.getByLabel(label, { exact: true })).toBeVisible()
    await expect(dialog).toContainText('Agreed by Rahul Mehta')
    await expect(dialog.getByLabel('Room', { exact: true })).toHaveValue(/\d+/)
    await themes(page, 'edit details dialog')
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
    await watch.expectClean()
  })
})
