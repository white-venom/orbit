// Request 152: Admin → Dashboard PCs (super admins): the empty list, "Add PCs" (search, pick, "Confirm it's you"),
// the new row with its state, and "Turn off". axe in light and dark, English only.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, settle, watchPage } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test.describe('dashboard PCs', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('add a PC, see its state, turn it off', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/admin/dashboard-pcs')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Dashboard PCs' })).toBeVisible()
    await expect(page.getByText('No Dashboard PCs yet')).toBeVisible()
    await bothThemes(page, 'dashboard pcs')
    await expectEnglishOnly(page, 'dashboard pcs')

    await page.getByRole('button', { name: 'Add PCs' }).click()
    const add = page.getByRole('dialog', { name: 'Add Dashboard PCs' })
    await expect(add).toContainText('Use it only on PCs of people who open the dashboard.')
    const list = add.getByRole('list', { name: 'PCs' })
    await expect(list.getByRole('checkbox').first()).toBeVisible()
    const first = list.getByRole('listitem').first()
    const name = ((await first.locator('span').first().textContent()) ?? '').trim()
    await add.getByLabel('Search PCs').fill(name)
    await expect(list.getByRole('listitem')).toHaveCount(1)
    await bothThemes(page, 'add dashboard pcs')
    await list.getByRole('checkbox').first().check()

    watch.allow(/^\/api\/admin\/dashboard-pcs$/, 403)
    await add.getByRole('button', { name: 'Add 1 PC' }).click()
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByRole('status').filter({ hasText: '1 PC added' })).toBeVisible()

    const table = page.getByRole('table', { name: 'Dashboard PCs' })
    const row = table.getByRole('row').filter({ hasText: name })
    await expect(row).toBeVisible()
    // Demo data: Ready with the demo remote control, or Failed with a plain reason when no installer is uploaded.
    await expect(row.getByText(/^(Ready|Failed|Waiting)$/)).toBeVisible()

    await row.getByRole('button', { name: 'Turn off' }).click()
    const ask = page.getByRole('dialog', { name: `Turn off Dashboard PC on ${name}?` })
    await expect(ask).toContainText('The Orbit names stay')
    await ask.getByRole('button', { name: 'Turn off' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${name}: turning off` })).toBeVisible()
    watch.expectClean()
  })
})
