// Multiple monitors (demo mode): the "Monitors" optional column and its "2 or more monitors" filter in the Devices list,
// the "N monitors" line in the device page's Hardware card header, and each session's screens in the Users tab.
import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, moreFilter, settle, watchPage } from './helpers'

const SHOWCASE = 'HO-R1-PC01' // the demo PC with two monitors (backend app/demo_pc_data.py)

type Row = { id: number; hostname: string; online: string; users_count: number | null; monitors_count: number | null }

test.describe('Monitors', () => {
  test('device list: Monitors column and the 2-or-more filter', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    await page.goto('/devices')
    await settle(page)
    await expect(page.getByRole('columnheader', { name: 'Monitors', exact: true })).toHaveCount(0) // optional

    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Monitors', exact: true }).click()
    await page.keyboard.press('Escape')
    const header = page.getByRole('columnheader', { name: 'Monitors', exact: true })
    await expect(header).toBeVisible()
    await header.getByRole('button').click()
    await expect(header).toHaveAttribute('aria-sort', /ascending|descending/)

    await (await moreFilter(page, 'Monitors')).selectOption('multi')
    await expect(page).toHaveURL(/monitors=multi/)
    await settle(page)
    const rows = page.getByRole('table', { name: 'Devices' }).locator('tbody tr')
    await expect(rows.first()).toBeVisible()
    await expect(rows.filter({ hasText: SHOWCASE })).toHaveCount(1)
    // Every shown row has 2 or more monitors: the number in the Monitors cell.
    const counts = await rows.evaluateAll((trs) =>
      trs.map((tr) => {
        const at = Array.from(tr.closest('table')!.querySelectorAll('th')).findIndex((th) => th.textContent?.trim() === 'Monitors')
        return Number((tr.querySelectorAll('td')[at]?.textContent ?? '').trim())
      }),
    )
    expect(counts.length).toBeGreaterThan(0)
    for (const n of counts) expect(n).toBeGreaterThanOrEqual(2)
    await expectA11y(page, 'device list monitors filter')
    watch.expectClean()
  })

  test('device page: monitors in the Hardware header; Users tab lists the session screens', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
    const one = await page.request.get('/api/devices', { params: { q: SHOWCASE, state: 'approved' } })
    const d = ((await one.json()).items as Row[]).find((x) => x.hostname === SHOWCASE)!
    expect(d.monitors_count).toBe(2)

    await page.goto(`/devices/${d.id}`)
    await settle(page)
    const hw = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Hardware', exact: true }) })
    await expect(hw.getByText('2 monitors', { exact: true })).toBeVisible()
    await expect(hw.getByText('Monitors (2)')).toBeVisible() // the existing list rows stay

    // A PC with a logged-in user: its Users tab says how many screens the session has.
    const all = await page.request.get('/api/devices', { params: { type: 'pc', limit: 500 } })
    const pc = ((await all.json()).items as Row[]).filter((p) => p.online === 'online' && p.users_count === 1)[0]
    const detail = await (await page.request.get(`/api/devices/${pc.id}`)).json()
    const shown = (detail.users[0].screens ?? []) as { w: number; h: number }[]
    expect(shown.length).toBeGreaterThanOrEqual(2)
    await page.goto(`/devices/${pc.id}?tab=users`)
    await settle(page)
    const table = page.getByRole('table', { name: 'Logged-in users' })
    await expect(table.getByRole('columnheader', { name: 'Screens' })).toBeVisible()
    await expect(table.getByText(`${shown.length} screens: ${shown.map((s) => `${s.w}×${s.h}`).join(', ')}`)).toBeVisible()
    await expectA11y(page, 'users tab screens')
    watch.expectClean()
  })
})
