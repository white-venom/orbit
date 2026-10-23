// Devices list: the "Columns" chooser (show / hide / remembered per browser), the inventory columns (brand,
// model, processor, RAM, storage, antivirus, Windows activation), their filters, the Windows activation row on
// the device page and the Security page's activation numbers.
// Checks axe in light and dark, English only, 1440 px fit and no sideways page scroll at 375 px.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, moreFilter, screenshot, settle, watchPage } from './helpers'

// The type is a small line under the hostname in the default set (the Type column is one tick away).
// The default set at 1440 px. Its 7th column, 'User' (who normally uses the PC, as typed in Orbit Setup; request 75;
// "User (from PC helper)" in Columns), shows from 1536 px: with real names it doesn't fit the 1440 px card.
const DEFAULT_HEADERS = ['Hostname', 'Status', 'Branch → Room', 'IP', 'Internet', 'Last used']
const WIDE_DEFAULT_HEADERS = [...DEFAULT_HEADERS, 'User']
const FULL_HD_DEFAULT_HEADERS = [...WIDE_DEFAULT_HEADERS, 'PC specs', 'Antivirus'] // from 1920 px (request 161)

function table(page: Page) {
  return page.getByRole('table', { name: 'Devices' })
}

async function headers(page: Page): Promise<string[]> {
  const cells = table(page).locator('thead th')
  const out: string[] = []
  for (const th of await cells.all()) if (await th.isVisible()) out.push((await th.innerText()).trim())
  return out
}

async function a11yBothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** The table's scroll box: how much wider the table is than the card. */
async function tableFit(page: Page) {
  return table(page).evaluate((t) => {
    const box = t.parentElement as HTMLElement
    // Column widths, for the failure message.
    const widths = [...t.querySelectorAll('thead th')].map((th) => `${th.textContent}=${Math.round(th.getBoundingClientRect().width)}`)
    return { scroll: box.scrollWidth, client: box.clientWidth, widths: widths.join(', ') }
  })
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get(`/api/devices?q=${hostname}`)
  const body = (await res.json()) as { items: { id: number; hostname: string }[] }
  const d = body.items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

test.describe('Device list columns', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('the default set fits, the chooser shows and hides columns, and the choice survives a reload', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    await settle(page)

    // Compact default: fits at 1440 px with the sidebar and the branch tree open.
    expect(await headers(page)).toEqual(DEFAULT_HEADERS)
    const fit = await tableFit(page)
    expect(fit.scroll, `table ${fit.scroll}px in a ${fit.client}px card (${fit.widths})`).toBeLessThanOrEqual(fit.client + 1)
    await expectNoOverflow(page, 'devices 1440')

    const button = page.getByRole('button', { name: /^Columns: 9 of \d+ shown$/ })
    // The total comes from the column registry (other columns may be added later).
    const total = Number((await button.getAttribute('aria-label'))?.match(/of (\d+)/)?.[1])
    expect(total).toBeGreaterThanOrEqual(20)
    await button.click()
    const menu = page.getByRole('menu')
    await expect(menu).toBeVisible()
    await expect(menu.getByRole('menuitemcheckbox', { name: /^Hostname/ })).toHaveAttribute('aria-checked', 'true')
    await expect(menu.getByRole('menuitemcheckbox', { name: /^Hostname/ })).toHaveAttribute('aria-disabled', 'true')
    await expect(menu.getByRole('menuitem', { name: 'Reset to default' })).toHaveAttribute('aria-disabled', 'true')
    await page.mouse.move(0, 0)
    await a11yBothThemes(page, 'columns menu')
    await expectEnglishOnly(page, 'columns menu')

    // Several picks in one go: the menu stays open.
    // PC specs and Antivirus are in the default set (request 161): they stay ticked.
    for (const name of ['Brand', 'Processor', 'RAM', 'Storage', 'Windows activation'])
      await menu.getByRole('menuitemcheckbox', { name, exact: true }).click()
    await menu.getByRole('menuitemcheckbox', { name: 'Internet', exact: true }).click()
    await expect(menu.getByRole('menuitemcheckbox', { name: 'Internet', exact: true })).toHaveAttribute('aria-checked', 'false')
    // Keyboard: arrows move, Space ticks.
    await menu.getByRole('menuitemcheckbox', { name: 'Model', exact: true }).focus()
    await page.keyboard.press('Space')
    await expect(menu.getByRole('menuitemcheckbox', { name: 'Model', exact: true })).toHaveAttribute('aria-checked', 'true')
    await page.keyboard.press('Escape')
    await expect(menu).toHaveCount(0)
    await expect(page.getByRole('button', { name: /^Columns: \d+ of \d+ shown$/ })).toBeFocused() // focus goes back

    // A picked set shows every chosen column at every width, so the helper's User shows too.
    const picked = [...DEFAULT_HEADERS.filter((h) => h !== 'Internet'), 'User', 'PC specs', 'Brand', 'Model', 'Processor', 'RAM', 'Storage', 'Antivirus', 'Windows activation']
    expect(await headers(page)).toEqual(picked)
    await expect(page.getByRole('button', { name: `Columns: ${picked.length} of ${total} shown` })).toBeVisible()

    // The new cells: text with every status, numbers right-aligned.
    await page.getByRole('textbox', { name: 'Search devices' }).fill('HO-R1-PC01')
    await settle(page)
    const pc = table(page).locator('tbody tr').filter({ hasText: 'HO-R1-PC01' })
    await expect(pc).toContainText(/Dell|HP|Lenovo/)
    await expect(pc).toContainText(/Intel Core i\d-\d+/)
    await expect(pc).toContainText(/\d+ GB · \d+(\.\d)? GB free/)
    await expect(pc).toContainText('Activated')
    const ram = table(page).locator('thead th').filter({ hasText: 'RAM' })
    await expect(ram).toHaveClass(/text-right/)
    await page.getByRole('textbox', { name: 'Search devices' }).fill('')
    await settle(page)

    // Filters: Windows not activated, then antivirus off.
    await (await moreFilter(page, 'Windows activation')).selectOption('not_licensed')
    await expect(page).toHaveURL(/activation=not_licensed/)
    await settle(page)
    const rows = table(page).locator('tbody tr')
    await expect(rows).toHaveCount(4)
    await expect(rows.filter({ hasText: 'HO-R3-PC11' })).toContainText('Not activated')
    await expect(rows.filter({ hasText: 'HO-R2-PC19' })).toContainText('Grace period')
    await (await moreFilter(page, 'Windows activation')).selectOption('')
    await (await moreFilter(page, 'Antivirus')).selectOption('off')
    await expect(page).toHaveURL(/antivirus=off/)
    await settle(page)
    // Retrying check: the previous rows stay on screen until the filtered list arrives (a one-time read saw them).
    // The Antivirus cell names the product and says "Off" (not "Offline" as in the status column).
    await expect(rows).not.toHaveCount(0)
    await expect(rows.filter({ hasNot: page.getByRole('cell', { name: /\sOff$/ }) })).toHaveCount(0)
    await (await moreFilter(page, 'Antivirus')).selectOption('')
    await settle(page)

    // Request 161: PC specs line and the "May block Orbit" filter (the demo has 360 and Quick Heal PCs).
    await expect(table(page).locator('tbody tr').first().getByRole('cell', { name: /GB RAM/ })).toBeVisible()
    await (await moreFilter(page, 'May block Orbit')).selectOption('may_block')
    await expect(page).toHaveURL(/av_risk=may_block/)
    await settle(page)
    await expect(rows.filter({ hasText: 'BR1-R2-PC08' })).toContainText('360 Total Security')
    await expect(rows.filter({ hasText: 'HO-R2-PC15' })).toContainText('Quick Heal')
    await (await moreFilter(page, 'May block Orbit')).selectOption('')
    await settle(page)

    // Remembered per browser.
    await page.reload()
    await settle(page)
    expect(await headers(page)).toEqual(picked)

    // Show all: the table scrolls inside its card, the hostname stays pinned, the page never scrolls sideways.
    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('menuitem', { name: 'Show all' }).click()
    await page.keyboard.press('Escape')
    expect(await headers(page)).toHaveLength(total)
    await expect(page.getByRole('menuitem', { name: 'Show all' })).toHaveCount(0)
    const wide = await tableFit(page)
    expect(wide.scroll).toBeGreaterThan(wide.client)
    const first = table(page).locator('tbody tr').first().locator('td').first()
    const before = await first.boundingBox()
    await table(page).evaluate((t) => (t.parentElement as HTMLElement).scrollBy({ left: 600 }))
    expect((await first.boundingBox())?.x).toBeCloseTo(before?.x ?? 0, 0)
    await expectNoOverflow(page, 'devices, all columns, 1440')
    await page.mouse.move(0, 0)
    await a11yBothThemes(page, 'devices, all columns')
    await screenshot(page, 'device-columns-all-1440-light')

    await page.setViewportSize({ width: 375, height: 800 })
    await page.waitForTimeout(300)
    await expectNoOverflow(page, 'devices, all columns, 375')
    await screenshot(page, 'device-columns-all-375-light')
    await page.setViewportSize({ width: 1440, height: 900 })

    // Reset to default.
    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('menuitem', { name: 'Reset to default' }).click()
    await page.keyboard.press('Escape')
    expect(await headers(page)).toEqual(DEFAULT_HEADERS)
    expect(await page.evaluate(() => localStorage.getItem('orbit-device-columns'))).toBeNull()
    watch.expectClean()
  })

  test('a broken saved choice falls back to the default; phones keep the status next to the name', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    await page.evaluate(() => localStorage.setItem('orbit-device-columns', '{"v":1,"cols":'))
    await page.reload()
    await settle(page)
    expect(await headers(page)).toEqual(DEFAULT_HEADERS)

    await page.setViewportSize({ width: 375, height: 800 })
    await page.waitForTimeout(300)
    expect(await headers(page)).toEqual(['Hostname', 'IP'])
    const firstRow = table(page).locator('tbody tr').first()
    await expect(firstRow.locator('td').first()).toContainText(/Online|Offline|Unknown/)
    await expectNoOverflow(page, 'devices 375')
    await expectEnglishOnly(page, 'devices 375')
    await screenshot(page, 'device-columns-default-375-light')
    watch.expectClean()
  })

  test('device page: Windows activation, brand and serial; Security page counts', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto(`/devices/${await deviceId(page, 'HO-R3-PC11')}`)
    await settle(page)
    const row = page.locator('dt', { hasText: 'Windows activation' }).locator('xpath=following-sibling::dd[1]')
    await expect(row).toContainText('Not activated')
    await expect(row).toContainText('Settings → System → Activation')
    await expect(row).toContainText(/key ends in [A-Z0-9]{5}/)
    await expect(page.locator('dt', { hasText: /^Brand$/ })).toBeVisible()
    await expect(page.getByText('Windows is not activated')).toBeVisible() // security issue
    await page.mouse.move(0, 0)
    await a11yBothThemes(page, 'device page, not activated')
    await expectEnglishOnly(page, 'device page')

    await page.goto(`/devices/${await deviceId(page, 'HO-R1-PC01')}`)
    await settle(page)
    const ok = page.locator('dt', { hasText: 'Windows activation' }).locator('xpath=following-sibling::dd[1]')
    await expect(ok).toContainText(/Activated \((OEM|Retail)\)/)
    await expect(ok).not.toContainText('Settings →')

    await page.goto('/security')
    await settle(page)
    const tile = page.getByRole('link', { name: /Windows not activated/ }).first()
    await expect(tile).toContainText('4')
    await tile.click()
    await expect(page).toHaveURL(/\/devices\?activation=not_licensed$/)
    await settle(page)
    await expect(table(page).locator('tbody tr')).toHaveCount(4)
    await page.goto('/security?kind=windows_not_activated&severity=all')
    await settle(page)
    await expect(page.getByRole('combobox', { name: 'Issue type' })).toHaveValue('windows_not_activated')
    await expect(page.getByRole('table', { name: 'Security issues' }).locator('tbody tr')).toHaveCount(4)
    await page.mouse.move(0, 0)
    await a11yBothThemes(page, 'security page')
    await expectNoOverflow(page, 'security 1440')
    watch.expectClean()
  })

  test('the PC helper columns: user (default on wide screens), name and department, searchable and sortable', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    const id = await deviceId(page, 'HO-R2-PC03')
    // The demo data has Orbit Setup details on this PC: put them back afterwards.
    const before = (await (await page.request.get(`/api/devices/${id}`)).json()) as Record<string, string | null>
    const original = { alias: before.alias, assigned_user: before.assigned_user, department: before.department }
    const details = { alias: 'Dealer desk seven', assigned_user: 'Kavita Ramaswamy Iyer', department: 'Back office' }
    expect((await page.request.patch(`/api/devices/${id}`, { data: details })).status()).toBe(200)
    try {
      // A wide screen (1600 px): the helper's user is in the default set, and the set still fits its card.
      await page.setViewportSize({ width: 1600, height: 900 })
      await page.reload()
      await settle(page)
      expect(await headers(page)).toEqual(WIDE_DEFAULT_HEADERS)
      const fit = await tableFit(page)
      expect(fit.scroll, `table ${fit.scroll}px in a ${fit.client}px card (${fit.widths})`).toBeLessThanOrEqual(fit.client + 1)
      // Full HD (1920 px): PC specs and Antivirus join the default set, and it still fits.
      await page.setViewportSize({ width: 1920, height: 1000 })
      await page.reload()
      await settle(page)
      expect(await headers(page)).toEqual(FULL_HD_DEFAULT_HEADERS)
      const fit2 = await tableFit(page)
      expect(fit2.scroll, `table ${fit2.scroll}px in a ${fit2.client}px card (${fit2.widths})`).toBeLessThanOrEqual(fit2.client + 1)
      await page.setViewportSize({ width: 1600, height: 900 })
      await page.reload()
      await settle(page)
      // Search by what was typed in the helper: the user, the name, the department.
      for (const q of ['ramaswamy', 'dealer desk seven', 'back office']) {
        await page.getByRole('textbox', { name: 'Search devices' }).fill(q)
        await settle(page)
        await expect(table(page).locator('tbody tr').filter({ hasText: 'HO-R2-PC03' }), q).toHaveCount(1)
      }
      const row = table(page).locator('tbody tr').filter({ hasText: 'HO-R2-PC03' })
      await expect(row).toContainText('Kavita Ramaswamy Iyer') // default column
      await page.getByRole('button', { name: /^Columns/ }).click()
      const menu = page.getByRole('menu')
      await menu.getByRole('menuitemcheckbox', { name: 'Name (from PC helper)', exact: true }).click()
      await menu.getByRole('menuitemcheckbox', { name: 'Department', exact: true }).click()
      await page.keyboard.press('Escape')
      // (PC specs and Antivirus are default columns too, so a picked set keeps them at every width.)
      const pickedHelper = [...WIDE_DEFAULT_HEADERS, 'Name (PC helper)', 'Department', 'PC specs', 'Antivirus']
      expect(await headers(page)).toEqual(pickedHelper)
      await expect(row).toContainText('Dealer desk seven')
      await expect(row).toContainText('Back office')

      // A picked set shows its columns at 1440 px too (the table scrolls inside its card, never the page).
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.waitForTimeout(300)
      expect(await headers(page)).toEqual(pickedHelper)

      // Empty values show a dash; the column sorts.
      await page.getByRole('textbox', { name: 'Search devices' }).fill('HO-R1-PC01')
      await settle(page)
      const col = (await headers(page)).indexOf('User')
      const cell = table(page).locator('tbody tr').filter({ hasText: 'HO-R1-PC01' }).first().locator('td').nth(col)
      await expect(cell).toHaveText('—')
      await page.getByRole('textbox', { name: 'Search devices' }).fill('')
      await settle(page)
      const header = table(page).locator('thead th').filter({ hasText: /^User$/ })
      await header.getByRole('button').click()
      await expect(header).toHaveAttribute('aria-sort', /ascending|descending/)
      await page.mouse.move(0, 0)
      await expectNoOverflow(page, 'devices, helper columns, 1440')
      watch.expectClean()
    } finally {
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.request.patch(`/api/devices/${id}`, { data: original })
      await page.evaluate(() => localStorage.removeItem('orbit-device-columns'))
    }
  })
})
