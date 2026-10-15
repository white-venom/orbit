// T5: both lists of the Pending page ("Waiting for approval", "Unknown devices") share one component: a header that
// opens and closes the list (count shown, remembered per browser), a search over every visible value, filters in a
// popover with a chip bar and "Clear", click-to-sort columns, and a per-row actions menu. 1440 and 375 px, light and
// dark, keyboard. Nothing is changed here (dialogs are cancelled), so the demo data stays as the other specs expect;
// pending-fixtures.ts keeps the demo's "Sales desk 26" on the list whatever ran before.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'
import { keepSalesDeskPending } from './pending-fixtures'

async function themes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(250)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

const waitingRows = (page: Page) => page.getByRole('table', { name: 'Pending devices' }).locator('tbody tr')
const unknownRows = (page: Page) => page.getByRole('table', { name: 'Unknown devices' }).locator('tbody tr')

test.describe('Pending lists', () => {
  test('search, filters with chips, sort and the open / closed state', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await keepSalesDeskPending(page)
    await page.goto('/pending')
    await settle(page)
    const all = await waitingRows(page).count()
    expect(all).toBeGreaterThan(1)

    // PCs Orbit only saw through Remote Desktop have their own list below, apart from the ones that asked to join.
    await expect(page.getByRole('button', { name: /^Seen only through Remote Desktop/ })).toBeVisible()

    // The header opens and closes the list; the count is in it; the choice survives a reload.
    const header = page.getByRole('button', { name: /^Asked to join/ })
    await expect(header).toHaveAttribute('aria-expanded', 'true')
    await expect(header).toContainText(String(all))
    await header.click()
    await expect(header).toHaveAttribute('aria-expanded', 'false')
    await expect(page.getByRole('table', { name: 'Pending devices' })).toHaveCount(0)
    await page.reload()
    await settle(page)
    await expect(page.getByRole('button', { name: /^Asked to join/ })).toHaveAttribute('aria-expanded', 'false')
    await page.getByRole('button', { name: /^Asked to join/ }).click()
    await expect(waitingRows(page)).toHaveCount(all)

    // Search over visible values (the alias, the code's name ...), with a chip and Clear.
    const search = page.getByRole('searchbox', { name: 'Search devices waiting for approval' })
    await search.fill('sales desk 26')
    await expect(waitingRows(page)).toHaveCount(1)
    await expect(waitingRows(page).first()).toContainText('DESKTOP-7GH2K1Q')
    await expect(page.getByRole('button', { name: /^Asked to join/ })).toContainText(`1 of ${all}`)
    await expect(page.getByRole('group', { name: 'Active filters: Asked to join' })).toContainText('Search: “sales desk 26”')
    await page.getByRole('group', { name: 'Active filters: Asked to join' }).getByRole('button', { name: 'Clear' }).click()
    await expect(waitingRows(page)).toHaveCount(all)
    await expect(search).toHaveValue('')

    // A filter from the popover: the install code's name.
    await page.getByRole('button', { name: 'Filters' }).first().click()
    const filters = page.getByRole('dialog', { name: 'Filter: Asked to join' })
    await expect(filters).toBeVisible()
    await filters.getByLabel('Install code').selectOption({ label: 'New PCs in Head Office (1)' })
    await page.keyboard.press('Escape')
    await expect(waitingRows(page)).toHaveCount(1)
    const chips = page.getByRole('group', { name: 'Active filters: Asked to join' })
    await expect(chips).toContainText('Install code: New PCs in Head Office')
    await chips.getByRole('button', { name: 'Remove Install code: New PCs in Head Office' }).click()
    await expect(waitingRows(page)).toHaveCount(all)

    // A date range that leaves nothing: the "no match" state offers Clear.
    await page.getByRole('button', { name: 'Filters' }).first().click()
    await page.getByRole('dialog', { name: 'Filter: Asked to join' }).getByLabel('Requested from').fill('2099-01-01')
    await page.keyboard.press('Escape')
    await expect(page.getByText('No pending device matches the search or filters')).toBeVisible()
    await page.getByRole('button', { name: 'Clear the search and filters' }).click()
    await expect(waitingRows(page)).toHaveCount(all)

    // Click-to-sort: IP ascending.
    await page.getByRole('table', { name: 'Pending devices' }).getByRole('button', { name: 'IP' }).click()
    const ips = (await waitingRows(page).locator('td:nth-child(5)').allInnerTexts()).map((t) => t.trim()).filter((t) => /\d+\.\d+/.test(t))
    const key = (ip: string) => ip.split('.').map((p) => p.padStart(3, '0')).join('.')
    expect(ips.map(key)).toEqual([...ips.map(key)].sort())

    // The unknown devices list has the same tools.
    const unknownAll = await unknownRows(page).count()
    expect(unknownAll).toBeGreaterThan(1)
    const firstIp = (await unknownRows(page).first().locator('td').first().innerText()).trim()
    await page.getByRole('searchbox', { name: 'Search unknown devices' }).fill(firstIp)
    await expect(unknownRows(page).first()).toContainText(firstIp)
    await page.getByRole('group', { name: 'Active filters: Unknown devices' }).getByRole('button', { name: 'Clear' }).click()
    await expect(unknownRows(page)).toHaveCount(unknownAll)

    // The several-branches checkbox is one of the filters: a chip, and "Clear" turns it off.
    const several = page.getByRole('checkbox', { name: /Only PCs that use RDP servers of several branches/ })
    await several.click()
    const waitingChips = page.getByRole('group', { name: 'Active filters: Asked to join' })
    await expect(waitingChips).toContainText('Uses RDP servers of several branches')
    await waitingChips.getByRole('button', { name: 'Clear' }).click()
    await expect(several).not.toBeChecked()
    await expect(waitingRows(page)).toHaveCount(all)

    await themes(page, 'pending lists')
    await expectEnglishOnly(page, 'pending lists')
    await expectNoOverflow(page, 'pending lists at 1440 px')
    await watch.expectClean()
  })

  test('row menus: every action, by mouse and keyboard', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await keepSalesDeskPending(page)
    await page.goto('/pending')
    await settle(page)

    const menuButton = page.getByRole('button', { name: 'Actions for Sales desk 26' })
    await menuButton.click()
    const menu = page.getByRole('menu')
    await expect(menu.getByRole('menuitem')).toHaveText([
      'Approve to Head Office → Sales',
      'Approve to…',
      'Edit details…',
      'Open device page',
      'Reject…',
    ])
    await themes(page, 'pending row menu')
    await menu.getByRole('menuitem', { name: 'Approve to…' }).click()
    const approve = page.getByRole('dialog', { name: 'Approve Sales desk 26' })
    await expect(approve.getByLabel('Room')).toHaveValue(/\d+/) // the room it asked for
    await approve.getByRole('button', { name: 'Cancel' }).click()

    // Keyboard: Enter opens the menu, the arrows move, Enter picks; Escape closes a dialog.
    await menuButton.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('menu')).toBeVisible()
    await page.keyboard.press('End')
    await expect(page.getByRole('menuitem', { name: 'Reject…' })).toBeFocused()
    await page.keyboard.press('Enter')
    const reject = page.getByRole('dialog', { name: 'Reject Sales desk 26?' })
    await expect(reject).toBeVisible()
    await reject.getByRole('button', { name: 'Cancel' }).click()
    await expect(reject).toHaveCount(0)

    await menuButton.click()
    await page.getByRole('menuitem', { name: 'Open device page' }).click()
    await expect(page).toHaveURL(/\/devices\/\d+$/)
    await page.goBack()
    await settle(page)

    // An unknown device's menu.
    const firstUnknown = unknownRows(page).first()
    await firstUnknown.getByRole('button', { name: /^Actions for / }).click()
    await expect(page.getByRole('menu').getByRole('menuitem')).toContainText(['Approve…', 'Ignore', 'Open device page'])
    await page.keyboard.press('Escape')
    await expect(page.getByRole('menu')).toHaveCount(0)

    // The Ignored devices list is the same kind of list: ignore one from its menu, find it there, restore it.
    const last = unknownRows(page).last()
    const ip = (await last.locator('td').first().innerText()).trim()
    const unknownRow = () => unknownRows(page).filter({ has: page.getByRole('cell', { name: ip, exact: true }) })
    await last.getByRole('button', { name: /^Actions for / }).click()
    await page.getByRole('menuitem', { name: 'Ignore' }).click()
    await expect(unknownRow()).toHaveCount(0)
    const ignoredHeader = page.getByRole('button', { name: /^Ignored devices/ })
    await expect(ignoredHeader).toHaveAttribute('aria-expanded', 'true')
    await page.getByRole('searchbox', { name: 'Search ignored devices' }).fill(ip)
    const ignored = page.getByRole('table', { name: 'Ignored devices' }).locator('tbody tr')
    await expect(ignored).toHaveCount(1)
    await ignored.first().getByRole('button', { name: /^Actions for / }).click()
    await expect(page.getByRole('menu').getByRole('menuitem')).toHaveText(['Restore to Unknown devices', 'Open device page'])
    await page.getByRole('menuitem', { name: 'Restore to Unknown devices' }).click()
    await expect(unknownRow()).toHaveCount(1)
    await watch.expectClean()
  })

  test('phone width: the lists, their toolbars and menus fit', async ({ page }) => {
    await apiLogin(page)
    const watch = watchPage(page)
    await page.setViewportSize({ width: 375, height: 800 })
    await keepSalesDeskPending(page)
    await page.goto('/pending')
    await settle(page)
    await expect(page.getByRole('searchbox', { name: 'Search devices waiting for approval' })).toBeVisible()
    await expectNoOverflow(page, 'pending lists at 375 px')
    await page.getByRole('button', { name: 'Filters' }).first().click()
    await expect(page.getByRole('dialog', { name: 'Filter: Asked to join' })).toBeVisible()
    await expectNoOverflow(page, 'pending filters at 375 px')
    await page.keyboard.press('Escape')
    await themes(page, 'pending lists at 375 px')
    await watch.expectClean()
  })
})
