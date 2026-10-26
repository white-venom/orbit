import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle } from './helpers'

// Request 167: "Old PC Helper (N)" on the Devices page: the table, one per-row Update (same dialog as the device page's
// "Update to latest") and "Update all". The API answers are mocked (backend: backend/tests/test_update_to_latest.py).

const LIST = {
  target_version: '0.7.7',
  items: [
    { device_id: 11, hostname: 'HO-R1-PC01', user_name: 'Ravi', current_version: '0.2.6', online: true, can_update: true, update_status: 'failed', update_error: 'hash mismatch' },
    { device_id: 12, hostname: 'HO-R1-PC02', user_name: null, current_version: '0.6.9', online: true, can_update: true, update_status: null, update_error: null },
    { device_id: 13, hostname: 'HO-R2-PC03', user_name: null, current_version: '0.5.0', online: false, can_update: true, update_status: null, update_error: null },
  ],
}
const plan = (cur: string) => ({
  outdated: true, can_update: true, blocker: null, current_version: cur, target_version: '0.7.7', path: 'repair',
  market_hours: false, market_hours_note: null, held: null, warning_text: 'IT is updating Orbit on this PC now.',
})
const done = {
  started: true, path: 'repair', message: 'Repair PC Helper started; it installs the latest PC Helper (2 to 6 minutes).', job_id: 7,
  from_version: '0.2.6', to_version: '0.7.7', market_hours_overridden: false, warning_sent: true, warning_note: 'The people signed in on the PC were told',
}

async function mock(page: import('@playwright/test').Page, posts: number[]) {
  await page.route('**/api/agent-updates/old-helpers', (route) => route.fulfill({ json: LIST }))
  await page.route(/\/api\/devices\/1[123]\/agent\/update-to-latest$/, async (route) => {
    const id = Number(/devices\/(\d+)\//.exec(route.request().url())![1])
    if (route.request().method() === 'POST') {
      posts.push(id)
      await route.fulfill({ json: done })
    } else await route.fulfill({ json: plan(id === 11 ? '0.2.6' : '0.6.9') })
  })
}

test('Old PC Helper: table, one Update, then Update all', async ({ page }) => {
  const posts: number[] = []
  await apiLogin(page)
  await mock(page, posts)
  await page.goto('/devices')
  await settle(page)
  await page.getByRole('button', { name: 'Old PC Helper (3)' }).click()
  const dlg = page.getByRole('dialog', { name: 'PCs with an old PC Helper' })
  await expect(dlg.getByTestId('old-helper-row')).toHaveCount(3)
  await expect(dlg).toContainText('0.2.6')
  await expect(dlg).toContainText('The latest PC Helper is 0.7.7')
  await expect(dlg.getByRole('button', { name: /Update HO-R2-PC03/ })).toBeDisabled()
  await expectA11y(page, 'old helpers dialog')
  await expectEnglishOnly(page, 'old helpers dialog')
  // one PC
  await dlg.getByRole('button', { name: /Update HO-R1-PC01/ }).click()
  const one = page.getByRole('dialog', { name: /Update PC Helper on HO-R1-PC01/ })
  await one.getByLabel('Type update to confirm').fill('update')
  await one.getByRole('button', { name: 'Update now' }).click()
  await expect(one).toContainText('Started')
  await one.getByRole('button', { name: 'Close' }).last().click()
  expect(posts).toEqual([11])
  // all online PCs
  await dlg.getByRole('button', { name: 'Update all' }).click()
  const all = page.getByRole('dialog', { name: 'Update all old PC Helpers?' })
  await expect(all).toContainText('2 online PCs will be updated now')
  await expect(all).toContainText('1 PC is off or not linked')
  await all.getByLabel('Type update to confirm').fill('update')
  await all.getByRole('button', { name: 'Update 2 PCs' }).click()
  await expect(all).toContainText('Done. 2 started.')
  expect(posts).toEqual([11, 11, 12])
})

test('Old PC Helper: fits 375 px', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 })
  await apiLogin(page)
  await mock(page, [])
  await page.goto('/devices')
  await settle(page)
  await page.getByRole('button', { name: 'Old PC Helper (3)' }).click()
  await expect(page.getByTestId('old-helper-row')).toHaveCount(3)
  await expectNoOverflow(page, 'old helpers 375')
})

