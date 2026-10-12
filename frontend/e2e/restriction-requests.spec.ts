// Phase 3 "Ask IT for USB access" on the demo data: Control → Restrictions → USB requests (the count on the tab and on
// the menu item, the
// waiting list, approve with "Confirm it's you" = an unlock, decline with a note, the history), axe in light and dark,
// 375 px, English only. The unlock it makes is ended again (the e2e specs share one database).
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

interface Req {
  id: number
  device_id: number
  hostname: string
  username: string
  state: string
  unlock_id: number | null
}

async function pending(page: Page): Promise<Req[]> {
  const res = await page.request.get('/api/restrictions/requests?status=pending')
  expect(res.status()).toBe(200)
  return ((await res.json()) as { items: Req[] }).items
}

test.describe('USB access requests', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('Requests tab: count, approve (an unlock), decline with a note, history, a11y and phone width', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/restrictions\/requests\/\d+\/approve$/, 403) // the first try asks "Confirm it's you"
    const waiting = await pending(page)
    expect(waiting.length, 'the demo seeds requests waiting for IT').toBeGreaterThanOrEqual(2)

    await page.goto('/control/restrictions')
    await settle(page)
    const tab = page.getByRole('tab', { name: /^USB requests/ })
    await expect(tab).toBeVisible()
    await expect(tab).toHaveAccessibleName(new RegExp(`^USB requests\\s*${waiting.length} waiting for IT$`))
    // The same number on the menu's Restrictions item (the cheap count call, for those who may answer requests).
    const badge = page.getByRole('navigation', { name: 'Main' }).getByTestId('nav-badge-usb_requests')
    await expect(badge).toHaveText(String(waiting.length))
    await tab.click()
    await expect(page).toHaveURL(/tab=requests/)
    await settle(page)
    const table = page.getByRole('table', { name: 'USB access requests waiting for IT' })
    await expect(table.locator('tbody tr')).toHaveCount(waiting.length)
    await expect(page.getByText(/Expires in \d+ min/).first()).toBeVisible()
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await expectA11y(page, `usb requests (${theme})`)
    }
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    await expectEnglishOnly(page, 'usb requests')

    // Approve the oldest: "Confirm it's you", then USB storage is unlocked on that PC.
    const first = waiting[0]
    const row = table.locator('tbody tr').filter({ hasText: first.hostname }).first()
    await row.getByRole('button', { name: 'Approve' }).click()
    const dialog = page.getByRole('dialog', { name: new RegExp(`Unlock USB on ${first.hostname}`) })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('For how long')).toHaveValue(/\d+/)
    await expectA11y(page, 'approve dialog')
    await dialog.getByLabel('Note to the PC user (optional)').fill('Only the client folder, please')
    await dialog.getByRole('button', { name: 'Approve' }).click()
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByText(new RegExp(`USB unlocked on ${first.hostname} until`))).toBeVisible()
    await settle(page)
    await expect(table.locator('tbody tr').filter({ hasText: first.hostname })).toHaveCount(0)

    // Decline the next one with a note.
    const second = waiting[1]
    await table.locator('tbody tr').filter({ hasText: second.hostname }).first().getByRole('button', { name: 'Decline' }).click()
    const decline = page.getByRole('dialog', { name: new RegExp(`Decline the USB request from ${second.username}`) })
    await decline.getByLabel('Note to the PC user (optional)').fill('Ask your manager first')
    await decline.getByRole('button', { name: 'Decline' }).click()
    await expect(page.getByText(`Request declined. ${second.username} sees it on the Orbit icon.`)).toBeVisible()
    await settle(page)
    if (waiting.length > 2) await expect(page.getByTestId('usb-requests-count')).toHaveText(`${waiting.length - 2} waiting for IT`)
    else await expect(page.getByTestId('usb-requests-count')).toHaveCount(0)
    if (waiting.length > 2) await expect(badge).toHaveText(String(waiting.length - 2))
    else await expect(badge).toHaveCount(0)

    // History: approved (an unlock until ...) and declined with the note.
    const history = page.getByRole('table', { name: 'Earlier USB access requests' })
    await expect(history.locator('tbody tr').filter({ hasText: first.hostname }).getByText(/Unlocked until .* by admin/)).toBeVisible()
    await expect(history.locator('tbody tr').filter({ hasText: second.hostname }).getByText('Declined by admin: Ask your manager first')).toBeVisible()

    // At 375 px the page still fits.
    await page.setViewportSize({ width: 375, height: 812 })
    await expect(page.getByRole('button', { name: 'Open menu' })).toBeVisible()
    await settle(page)
    await expectNoOverflow(page, 'usb requests 375px')
    await expectA11y(page, 'usb requests 375px')
    await page.setViewportSize({ width: 1440, height: 900 })

    // Put back: end the unlock the approval made; the audit log has both decisions.
    const res = await page.request.get('/api/restrictions/requests?status=history')
    const done = ((await res.json()) as { items: Req[] }).items.find((r) => r.id === first.id)
    expect(done?.state).toBe('approved')
    const end = await page.request.post(`/api/restrictions/devices/${first.device_id}/unlocks/${done!.unlock_id}/end`)
    expect(end.status()).toBe(200)
    const audit = await page.request.get('/api/audit?action=restrictions.request_&limit=50')
    const text = await audit.text()
    expect(text).toContain('restrictions.request_approve')
    expect(text).toContain('restrictions.request_decline')
    watch.expectClean()
  })
})
