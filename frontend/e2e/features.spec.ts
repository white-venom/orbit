// Interaction tests for the main screens, as the super admin.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, settle, watchPage } from './helpers'

function rows(page: Page, caption: string) {
  return page.getByRole('table', { name: caption, exact: true }).locator('tbody tr')
}

test.describe('screens', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('devices: tree filter, search, filters and a device with every tab', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    await settle(page)
    const tree = page.getByRole('tree', { name: 'Branches and rooms' })
    const all = rows(page, 'Devices')
    await expect(all.first()).toBeVisible()

    // Branch → room from the tree
    await tree.getByRole('treeitem', { name: /^Accounts/ }).first().click()
    await expect(page).toHaveURL(/room_id=\d+/)
    await settle(page)
    const count = await all.count()
    expect(count).toBeGreaterThan(0)
    // Branch → Room is the 3rd column (the type is a line under the hostname). Retrying checks: the list may still be
    // re-rendering after the filter (a one-time read once saw an empty cell).
    const rooms = all.locator('td:nth-child(3)')
    await expect(rooms.first()).toContainText('Accounts')
    await expect(rooms.filter({ hasNotText: 'Accounts' })).toHaveCount(0)
    await expect(tree.getByRole('treeitem', { name: /^Accounts/ }).first()).toHaveAttribute('aria-selected', 'true')

    // Keyboard: arrow keys move through the tree, left/right close and open a branch
    const branch = tree.locator('[data-branch-id]').first()
    await branch.focus()
    await expect(branch).toHaveAttribute('aria-expanded', 'true')
    await page.keyboard.press('ArrowLeft')
    await expect(branch).toHaveAttribute('aria-expanded', 'false')
    await page.keyboard.press('ArrowRight')
    await expect(branch).toHaveAttribute('aria-expanded', 'true')

    // Back to all devices, then search
    await tree.getByRole('treeitem', { name: /^All devices/ }).click()
    await expect(page).not.toHaveURL(/room_id/)
    await page.getByLabel('Search devices').fill('HO-SR-RDP0')
    await expect(page).toHaveURL(/q=HO-SR-RDP0/)
    await settle(page)
    await expect(all).not.toHaveCount(0)
    // Retrying check: the unfiltered rows stay on screen until the search result arrives.
    await expect(all.locator('td:first-child').filter({ hasNotText: 'HO-SR-RDP0' })).toHaveCount(0)

    // Status filter + type filter
    await page.getByLabel('Search devices').fill('')
    await page.getByRole('combobox', { name: 'Type' }).selectOption('rdp_server')
    await settle(page)
    await expect(page.getByText(/^20 devices$/)).toBeVisible()
    await page.getByRole('combobox', { name: 'Status' }).selectOption('offline')
    await settle(page)
    await expect(all.locator('td:nth-child(2)').filter({ hasNotText: 'Offline' })).toHaveCount(0)
    await page.getByRole('combobox', { name: 'Status' }).selectOption('')
    await settle(page)

    // Open an RDP server: every tab has content
    await all.filter({ hasText: 'HO-SR-RDP01' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP01' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('Usage', { exact: true })).toBeVisible()
    await expect(page.getByText('Hardware', { exact: true })).toBeVisible()

    // Retire asks first and names the device; Esc cancels
    await page.getByRole('button', { name: 'Retire' }).click()
    const confirm = page.getByRole('dialog', { name: 'Retire HO-SR-RDP01?' })
    await expect(confirm).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(confirm).toBeHidden()

    // Request 120: a reason box, and Undo for a minute brings the device back as it was
    await page.getByRole('button', { name: 'Retire' }).click()
    await confirm.getByLabel('Reason (optional)').fill('Clicked by mistake')
    await confirm.getByRole('button', { name: 'Retire device' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Devices' })).toBeVisible()
    const retired = page.getByRole('status').filter({ hasText: 'HO-SR-RDP01 retired' })
    await retired.getByRole('button', { name: 'Undo' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'HO-SR-RDP01 is back' })).toBeVisible()
    await expect(page.getByRole('heading', { level: 1, name: 'HO-SR-RDP01' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Retire' })).toBeVisible()
    await settle(page)

    await page.getByRole('tab', { name: /^Network/ }).click()
    await expect(page.getByRole('tabpanel').locator('tbody tr').first()).toBeVisible()
    await page.getByRole('tab', { name: /^Open ports/ }).click()
    await expect(page.getByRole('tabpanel').locator('tbody tr').first()).toBeVisible()
    await page.getByRole('tab', { name: /^Software/ }).click()
    const software = page.getByRole('tabpanel').locator('tbody tr')
    await expect(software.first()).toBeVisible()
    const before = await software.count()
    await page.getByLabel('Search software').fill('zzzz-no-such-app')
    await expect(software).toHaveCount(0)
    await page.getByLabel('Search software').fill('')
    await expect(software).toHaveCount(before)
    await page.getByRole('tab', { name: /^RDP sessions/ }).click()
    // Sessions on the server now, then its session history.
    await expect(page.getByRole('tabpanel').getByRole('table', { name: 'RDP sessions' }).first()).toBeVisible()
    await page.getByRole('tab', { name: 'Logins' }).click()
    await settle(page)
    await expect(page.getByRole('tabpanel').getByRole('table', { name: 'Login history' })).toBeVisible()

    // Back link
    await page.getByRole('link', { name: 'Devices' }).first().click()
    await expect(page.getByRole('heading', { level: 1, name: 'Devices' })).toBeVisible()
    watch.expectClean()
  })

  test('pending: approve by name, then bulk approve to a room', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/pending')
    await settle(page)
    const pending = rows(page, 'Pending devices')
    await expect(pending).toHaveCount(7)

    // A name without the BR-ROOM- pattern is skipped by "Approve by name", with a plain reason
    await page.getByLabel('Select DESKTOP-7GH2K1Q').check()
    await page.getByRole('button', { name: 'Approve by name' }).click()
    await expect(
      page.getByRole('alert').filter({ hasText: '0 approved, 1 skipped: DESKTOP-7GH2K1Q (name does not match a branch and room' }),
    ).toBeVisible()
    await expect(page.getByRole('alert')).toContainText('The skipped devices stay selected.')
    await page.getByRole('alert').getByRole('button', { name: 'Dismiss' }).click()
    await expect(pending).toHaveCount(7)
    // Skipped devices stay ticked, so every one of them is easy to find and fix.
    await expect(page.getByLabel('Select DESKTOP-7GH2K1Q')).toBeChecked()
    await page.getByLabel('Select DESKTOP-7GH2K1Q').uncheck()

    // Two devices whose names follow the BR-ROOM-NAME rule
    await page.getByLabel('Select HO-R2-PC26').check()
    await page.getByLabel('Select BR1-R2-PC19').check()
    await expect(page.getByText('2 selected')).toBeVisible()
    await page.getByRole('button', { name: 'Approve by name' }).click()
    await expect(page.getByRole('status').filter({ hasText: '2 devices approved' })).toBeVisible()
    await expect(pending).toHaveCount(5)

    // Two devices without a matching name go to a chosen room
    await page.getByLabel('Select DESKTOP-7GH2K1Q').check()
    await page.getByLabel('Select LAPTOP-SALES04').check()
    const approveToRoom = page.getByRole('button', { name: 'Approve to room' })
    await expect(approveToRoom).toBeDisabled()
    const room = page.getByRole('combobox', { name: 'Room' })
    const value = await room.locator('option', { hasText: /Head Office → Sales/ }).getAttribute('value')
    await room.selectOption(value!)
    await approveToRoom.click()
    // The first "2 devices approved" message may still be on screen (4 s) on a slow run: look at the newest one.
    await expect(page.getByRole('status').filter({ hasText: '2 devices approved' }).last()).toBeVisible()
    await expect(pending).toHaveCount(3)

    // "Select all" selects every row
    const selectAll = page.getByRole('table', { name: 'Pending devices', exact: true }).getByLabel('Select all')
    await selectAll.check()
    await expect(page.getByText('3 selected')).toBeVisible()
    await selectAll.uncheck()
    await expect(page.getByText('3 selected')).toBeHidden()

    // The approved devices are now in the devices list, in the right room
    await page.goto('/devices?q=LAPTOP-SALES04')
    await settle(page)
    await expect(rows(page, 'Devices')).toHaveCount(1)
    await expect(rows(page, 'Devices').first()).toContainText('Sales')
    await page.goto('/devices?q=HO-R2-PC26')
    await settle(page)
    await expect(rows(page, 'Devices').first()).toContainText('Sales')
    watch.expectClean()
  })

  test('rdp: live list with filters and the history tab', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/rdp')
    await settle(page)
    const live = rows(page, 'RDP sessions')
    await expect(live.first()).toBeVisible()
    const total = await live.count()

    await page.getByRole('combobox', { name: 'RDP host' }).selectOption({ label: 'HO-SR-RDP01' })
    await settle(page)
    await expect(live.locator('td:first-child').filter({ hasNotText: /^\s*HO-SR-RDP01\s*$/ })).toHaveCount(0)
    await page.getByRole('combobox', { name: 'RDP host' }).selectOption('')
    await settle(page)
    expect(await live.count()).toBe(total)

    await page.getByLabel('Search sessions').fill('zzzz-nobody')
    await settle(page)
    await expect(page.getByText('No sessions')).toBeVisible()
    await page.getByLabel('Search sessions').fill('')

    await page.getByRole('tab', { name: 'History' }).click()
    await settle(page)
    const history = page.getByRole('tabpanel').locator('tbody tr')
    await expect(history.first()).toBeVisible()

    // A server tile opens that server. Any online one: the demo takes an RDP server offline for an hour now and then
    // (HO-SR-RDP02 at some hours), and an offline tile shows no session count.
    const tile = page.getByRole('group', { name: 'RDP host tiles' }).getByRole('link', { name: /HO-SR-RDP\d+ \d+ sessions?/ }).first()
    const host = /HO-SR-RDP\d+/.exec((await tile.getAttribute('aria-label')) ?? (await tile.innerText()))?.[0]
    expect(host, 'an online RDP server tile').toBeTruthy()
    await tile.click()
    await expect(page.getByRole('heading', { level: 1, name: host })).toBeVisible()
    watch.expectClean()
  })

  test('security: filters, and a risky-port row filters the issues', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/security')
    await settle(page)
    const issues = rows(page, 'Security issues')
    await expect(issues.first()).toBeVisible()

    await page.getByRole('combobox', { name: 'Severity' }).selectOption('critical')
    await expect(page).toHaveURL(/severity=critical/)
    // Retrying checks (here and below): the previous rows stay on screen until the filtered list arrives.
    await expect(issues.locator('td:nth-child(3)').filter({ hasNotText: /^\s*Critical\s*$/ })).toHaveCount(0)

    await page.getByRole('combobox', { name: 'Severity' }).selectOption('all')
    await expect(page).toHaveURL(/severity=all/)
    await page.getByRole('combobox', { name: 'Issue type' }).selectOption('updates_pending')
    await expect(page).toHaveURL(/kind=updates_pending/)
    await expect(page).toHaveURL(/severity=all/)
    await expect(issues.locator('td:nth-child(4)').filter({ hasNotText: /update/i })).toHaveCount(0)

    await page.getByLabel('Search issues').fill('zzzz')
    await expect(page.getByText('No issues match these filters')).toBeVisible()
    await page.getByLabel('Search issues').fill('')
    await page.getByRole('combobox', { name: 'Issue type' }).selectOption('')

    // Click a risky-port row
    const portRow = rows(page, 'Risky ports').first()
    // The cell reads "7070 TCP": the protocol sits next to the port.
    const port = (await portRow.locator('td:first-child').innerText()).trim().match(/^\d+/)![0]
    await portRow.click()
    await expect(page).toHaveURL(new RegExp(`port=${port}`))
    await expect(page.getByRole('button', { name: new RegExp(`Port ${port}`) })).toBeVisible()
    await expect(portRow).toHaveAttribute('class', /bg-surface-3/)
    await expect(issues.first()).toBeVisible()
    await expect(issues.locator('td:nth-child(4)').filter({ hasNotText: port })).toHaveCount(0)

    // Keyboard works on rows too
    await page.getByRole('button', { name: new RegExp(`Port ${port}`) }).click()
    await expect(page).not.toHaveURL(/port=/)

    // An issue row opens the device
    await issues.first().click()
    await expect(page).toHaveURL(/\/devices\/\d+$/)
    watch.expectClean()
  })

  test('logins: filters and paging', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/logins')
    await settle(page)
    const table = rows(page, 'Login history')
    await expect(table.first()).toBeVisible()
    await page.getByRole('combobox', { name: 'Event type' }).selectOption('failed')
    await settle(page)
    // A wrong password inside a user's Remote Desktop session is a failed logon too.
    await expect(table.locator('td:nth-child(3)').filter({ hasNotText: /Failed|Wrong password/i })).toHaveCount(0)
    await page.getByRole('radio', { name: 'Today' }).click()
    await expect(page.getByRole('radio', { name: 'Today' })).toHaveAttribute('aria-checked', 'true')
    await settle(page)
    await page.getByRole('combobox', { name: 'Event type' }).selectOption('')
    await page.getByRole('radio', { name: '30 days' }).click()
    await settle(page)
    const older = page.getByRole('button', { name: 'Older events' })
    if (await older.isVisible()) {
      await older.click()
      await settle(page)
      await expect(page.getByRole('button', { name: 'Newer events' })).toBeEnabled()
    }
    watch.expectClean()
  })

  test('lines: selecting a line shows its details', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/lines')
    await settle(page)
    const cards = page.locator('button[aria-pressed]')
    expect(await cards.count()).toBeGreaterThan(1)
    await expect(cards.first()).toHaveAttribute('aria-pressed', 'true')
    const second = cards.nth(1)
    const name = (await second.locator('div.truncate').first().innerText()).trim()
    await second.click()
    await expect(second).toHaveAttribute('aria-pressed', 'true')
    await expect(cards.first()).toHaveAttribute('aria-pressed', 'false')
    await expect(page.getByRole('heading', { level: 2, name })).toBeVisible()
    await page.getByRole('radio', { name: '7d' }).click()
    await settle(page)
    watch.expectClean()
  })

  test('firewalls and networks render their data', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/firewalls')
    await settle(page)
    await expect(page.getByText('Internet lines (WAN ports)', { exact: true }).first()).toBeVisible()
    await page.goto('/networks')
    await settle(page)
    const nets = rows(page, 'Networks')
    await expect(nets.first()).toBeVisible()
    // Click the network's own cell: the Purpose cell holds a select that must not open the device list.
    await nets.first().getByRole('cell').first().click()
    await expect(page).toHaveURL(/\/devices\?network=/)
    watch.expectClean()
  })

  test('settings: headings only, open by click, by link and by search', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/settings?open=')
    await settle(page)
    const head = (name: string) => page.locator('[data-section] h2 > button', { hasText: name })
    // Collapsed: every heading shows its state, no control is on screen.
    await expect(head('Outside door')).toHaveAttribute('aria-expanded', 'false')
    await expect(page.getByText('Outside door: ', { exact: false }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Dark', exact: true })).toHaveCount(0)
    // A click opens it and puts it in the URL.
    await head('Theme').click()
    await expect(head('Theme')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByRole('button', { name: 'Dark', exact: true })).toBeVisible()
    await expect(page).toHaveURL(/open=theme/)
    // A link opens the right one.
    await page.goto('/settings?open=uninstall')
    await expect(head('PC Helper uninstall')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByLabel('Allow PC Helper uninstall without approval')).toBeVisible()
    // Search filters the headings and opens the match.
    await page.getByRole('searchbox', { name: 'Search settings' }).fill('remember')
    await expect(page.locator('[data-section]')).toHaveCount(1)
    await expect(head('Sign-in')).toHaveAttribute('aria-expanded', 'true')
    await page.getByRole('searchbox', { name: 'Search settings' }).fill('zzzz')
    await expect(page.getByText('No setting matches')).toBeVisible()
    watch.expectClean()
  })

  test('settings: theme switch and change password', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/auth\/change-password$/, 400)
    await page.goto('/settings?open=theme,password')
    await settle(page)

    await page.getByRole('button', { name: 'Dark', exact: true }).click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    expect(await page.evaluate(() => localStorage.getItem('orbit-theme'))).toBe('dark')
    await expect(page.getByRole('button', { name: 'Dark', exact: true })).toHaveAttribute('aria-pressed', 'true')
    // The top-bar toggle must agree with the page: one click goes back to light.
    await page.getByRole('button', { name: 'Toggle theme' }).click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    await expect(page.getByRole('button', { name: 'Light', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

    // Change password: wrong current password, mismatch, then a real change and back
    const card = page.locator('form').filter({ has: page.getByRole('button', { name: 'Change password' }) })
    await card.getByLabel('Current password').fill('wrong-password-1')
    await card.getByLabel('New password', { exact: true }).fill('orbit-new-pass-456')
    await card.getByLabel('Confirm new password').fill('orbit-new-pass-457')
    await card.getByRole('button', { name: 'Change password' }).click()
    await expect(card.getByText('Passwords do not match')).toBeVisible()
    await card.getByLabel('Confirm new password').fill('orbit-new-pass-456')
    await card.getByRole('button', { name: 'Change password' }).click()
    await expect(card.getByRole('alert')).toHaveText('Current password is wrong')

    await card.getByLabel('Current password').fill(ADMIN.password)
    await card.getByRole('button', { name: 'Change password' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Password changed' })).toBeVisible()
    await expect(card.getByLabel('Current password')).toHaveValue('')
    // Still signed in in this browser
    await page.reload()
    await expect(page.getByRole('heading', { level: 1, name: 'Settings' })).toBeVisible()

    // Change it back so the other tests keep working
    await card.getByLabel('Current password').fill('orbit-new-pass-456')
    await card.getByLabel('New password', { exact: true }).fill(ADMIN.password)
    await card.getByLabel('Confirm new password').fill(ADMIN.password)
    await card.getByRole('button', { name: 'Change password' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Password changed' }).last()).toBeVisible()
    watch.expectClean()
  })

  test('phone width: the menu drawer opens and navigates', async ({ page }) => {
    const watch = watchPage(page)
    await page.setViewportSize({ width: 375, height: 812 })
    await page.goto('/')
    await page.getByRole('button', { name: 'Open menu' }).click()
    const drawer = page.getByRole('complementary', { name: 'Menu' })
    await expect(drawer).toBeVisible()
    await drawer.getByRole('link', { name: 'Lines', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Lines' })).toBeVisible()
    await expect(drawer).toBeHidden()
    await page.getByRole('button', { name: 'Open menu' }).click()
    await page.keyboard.press('Escape')
    await expect(drawer).toBeHidden()
    watch.expectClean()
  })
})
