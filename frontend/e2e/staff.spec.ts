// Staff accounts end to end: create a limited staff user, sign in as them, reset their
// password (the admin re-enters their own password), and check the audit log.
import { expect, test } from '@playwright/test'
import {
  ADMIN,
  apiLogin,
  expectA11y,
  expectEnglishOnly,
  logoutViaMenu,
  screenshot,
  settle,
  uiLogin,
  watchPage,
} from './helpers'

const STAFF = {
  username: `e2e.staff${Date.now().toString().slice(-6)}`,
  fullName: 'Ravi Verma',
  designation: 'Accounts Executive',
  password: 'staff-pass-12345',
  ownPassword: 'staff-own-pass-111',
  newPassword: 'staff-reset-67890',
  ownPassword2: 'staff-own-pass-222',
}

/** A password set by an admin is temporary: the first sign-in asks for a new one. */
async function setOwnPassword(page: import('@playwright/test').Page, temporary: string, own: string) {
  await expect(page.getByRole('heading', { level: 1, name: 'Set a new password' })).toBeVisible()
  await page.getByLabel('Temporary password').fill(temporary)
  await page.getByLabel('New password', { exact: true }).fill(temporary)
  await page.getByLabel('Confirm new password').fill(temporary)
  await page.getByRole('button', { name: 'Save and continue' }).click()
  await expect(page.getByText('Choose a different password')).toBeVisible()
  await page.getByLabel('New password', { exact: true }).fill(own)
  await page.getByLabel('Confirm new password').fill(own)
  await page.getByRole('button', { name: 'Save and continue' }).click()
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Set a new password' })).toHaveCount(0)
}

test.describe.configure({ mode: 'serial' })

test.describe('staff with limited rights', () => {
  test('super admin creates a staff account with limited rights and scope', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/admin/staff')
    await settle(page)
    await page.getByRole('button', { name: 'Add staff' }).click()
    const dialog = page.getByRole('dialog', { name: 'Add staff' })
    await expect(dialog).toBeVisible()

    // Validation first
    await dialog.getByRole('button', { name: 'Create account' }).click()
    await expect(dialog.getByText('Name is required')).toBeVisible()
    await expect(dialog.getByText('At least 10 characters')).toBeVisible()

    await dialog.getByLabel('Full name').fill(STAFF.fullName)
    await dialog.getByLabel('Designation').fill(STAFF.designation)
    await dialog.getByLabel('Username').fill(STAFF.username)
    await dialog.getByLabel('Temporary password').fill(STAFF.password)

    // Rights: only "view devices" (the default) — make sure nothing else is ticked
    const checked = dialog.getByRole('checkbox', { checked: true })
    await expect(checked).toHaveCount(2) // view devices + all branches
    // Scope: one room only
    await dialog.getByRole('checkbox', { name: /All branches/ }).click()
    await dialog.getByRole('button', { name: 'Create account' }).click()
    await expect(dialog.getByText('Choose at least one branch or room')).toBeVisible()
    await dialog.getByRole('checkbox', { name: 'Accounts', exact: true }).first().click()
    await dialog.getByRole('button', { name: 'Create account' }).click()

    await expect(page.getByRole('status').filter({ hasText: `Account created for ${STAFF.fullName}` })).toBeVisible()
    await expect(dialog).toBeHidden()
    const row = page.getByRole('table', { name: 'Staff' }).locator('tbody tr', { hasText: STAFF.username })
    await expect(row).toContainText('Staff · 1 right')
    await expect(row).toContainText('Head Office → Accounts')
    // "1 right" opens the list of rights (click, not hover) and does not open the edit dialog
    await row.getByRole('button', { name: '1 right' }).click()
    const rights = page.getByRole('dialog', { name: `Rights of ${STAFF.fullName}` })
    await expect(rights).toBeVisible()
    await expect(rights.getByRole('listitem')).toHaveCount(1)
    await page.keyboard.press('Escape')
    await expect(rights).toBeHidden()
    await expect(page.getByRole('dialog', { name: `Edit ${STAFF.fullName}` })).toBeHidden()

    // Clicking the row opens the edit dialog; Esc closes it without saving
    await row.locator('td').first().click()
    const edit = page.getByRole('dialog', { name: `Edit ${STAFF.fullName}` })
    await expect(edit).toBeVisible()
    await expect(edit.getByLabel('Username')).toBeDisabled()
    await expectA11y(page, 'edit staff dialog')
    await page.keyboard.press('Escape')
    await expect(edit).toBeHidden()
    watch.expectClean()
  })

  test('the staff user sees only what they may see', async ({ page }) => {
    const watch = watchPage(page)
    // What the admin sees in that room, for comparison
    await apiLogin(page)
    const tree = (await (await page.request.get('/api/tree')).json()) as {
      name: string
      rooms: { id: number; name: string; total: number }[]
    }[]
    const accounts = tree.find((b) => b.name === 'Head Office')!.rooms.find((r) => r.name === 'Accounts')!
    await page.request.post('/api/auth/logout')

    await page.goto('/')
    await uiLogin(page, STAFF.username, STAFF.password)
    // The set-password screen must pass the same checks as the other screens
    await expect(page.getByRole('heading', { level: 1, name: 'Set a new password' })).toBeVisible()
    await expectA11y(page, 'set password (light)')
    await expectEnglishOnly(page, 'set password')
    await screenshot(page, 'set-password-1440-light')
    await setOwnPassword(page, STAFF.password, STAFF.ownPassword)
    await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()
    await settle(page)

    const nav = page.getByRole('navigation', { name: 'Main' })
    for (const visible of ['Overview', 'Devices', 'Login history', 'Security', 'Settings'])
      await expect(nav.getByRole('link', { name: visible })).toBeVisible()
    for (const hidden of ['Pending', 'RDP sessions', 'Lines', 'Firewalls', 'Networks', 'Staff', 'Audit log'])
      await expect(nav.getByRole('link', { name: hidden })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Account menu for Ravi Verma' })).toBeVisible()
    await expect(page.getByText('Welcome, Ravi Verma.', { exact: false })).toBeVisible()
    await expect(page.getByText(STAFF.designation).first()).toBeVisible()
    // No approval banner without the manage right. (An event about a device that was approved into this
    // room earlier may still say "New device waiting for approval": that is history, not the banner.)
    await expect(page.getByText(/new devices? (is|are) waiting for approval/)).toHaveCount(0)

    // Pages outside their rights show the "no access" page
    watch.allow(/^\/api\/(users|permissions|rdp\/.*|lines|firewalls|networks|audit|devices\/pending)$/, 403)
    for (const path of ['/admin/staff', '/admin/audit', '/rdp', '/lines', '/firewalls', '/networks', '/pending']) {
      await page.goto(path)
      await expect(page.getByText("You don't have access to this page")).toBeVisible()
    }
    await expectA11y(page, 'no access page')
    await expectEnglishOnly(page, 'no access page')
    await screenshot(page, 'no-access-1440-light')

    // Device list is limited to the one room
    await page.goto('/devices')
    await settle(page)
    const tree2 = page.getByRole('tree', { name: 'Branches and rooms' })
    await expect(tree2.getByRole('treeitem', { name: /^Head Office/ })).toBeVisible()
    await expect(tree2.getByRole('treeitem', { name: /^Branch/ })).toHaveCount(0)
    await expect(page.getByText(new RegExp(`^${accounts.total} devices$`))).toBeVisible()
    // Branch → Room is the 3rd column (the type is a line under the hostname).
    for (const t of await page.getByRole('table', { name: 'Devices' }).locator('tbody td:nth-child(3)').allInnerTexts())
      expect(t).toBe('Head Office → Accounts')
    // No manage buttons
    await expect(page.getByRole('button', { name: 'Add device' })).toHaveCount(0)

    // A device outside the scope is a 404
    await page.request.post('/api/auth/logout')
    await apiLogin(page)
    const other = (await (await page.request.get('/api/devices?q=BR1-&limit=1')).json()) as { items: { id: number }[] }
    await page.request.post('/api/auth/logout')
    await apiLogin(page, STAFF.username, STAFF.ownPassword)
    watch.allow(/^\/api\/devices\/\d+(\/metrics)?$/, 404)
    await page.goto(`/devices/${other.items[0].id}`)
    await expect(page.getByText('Could not load data')).toBeVisible()
    watch.expectClean()
  })

  test('super admin resets the staff password (needs own password)', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/users\/\d+\/reset-password$/, 400)
    await apiLogin(page)
    await page.goto('/admin/staff')
    await settle(page)
    await page.getByRole('button', { name: `Reset password for ${STAFF.username}` }).click()
    const dialog = page.getByRole('dialog', { name: `Reset password for ${STAFF.fullName}?` })
    await expect(dialog).toBeVisible()

    await dialog.getByLabel('New password', { exact: true }).fill(STAFF.newPassword)
    await dialog.getByLabel('Confirm new password').fill('something-else-1')
    await dialog.getByRole('button', { name: 'Reset password' }).click()
    await expect(dialog.getByText('Passwords do not match')).toBeVisible()
    await expect(dialog.getByText('Enter your own password to confirm it is you')).toBeVisible()

    await dialog.getByLabel('Confirm new password').fill(STAFF.newPassword)
    await dialog.getByLabel('Your password').fill('not-my-password')
    await dialog.getByRole('button', { name: 'Reset password' }).click()
    await expect(dialog.getByRole('alert')).toHaveText('Your password is wrong.')

    await dialog.getByLabel('Your password').fill(ADMIN.password)
    await dialog.getByRole('button', { name: 'Reset password' }).click()
    await expect(page.getByRole('status').filter({ hasText: `Password reset for ${STAFF.fullName}` })).toBeVisible()
    await expect(dialog).toBeHidden()

    // Own row has no reset button
    const me = page.getByRole('table', { name: 'Staff' }).locator('tbody tr', { hasText: '(you)' })
    await expect(me.getByRole('button', { name: /Reset password/ })).toHaveCount(0)

    // Old password no longer works, the new one does
    await logoutViaMenu(page)
    watch.allow(/\/api\/auth\/login$/, 401)
    await uiLogin(page, STAFF.username, STAFF.ownPassword)
    await expect(page.getByRole('alert')).toHaveText('Wrong username or password.')
    await page.getByLabel('Password', { exact: true }).fill(STAFF.newPassword)
    await page.getByRole('button', { name: 'Sign in' }).click()
    await setOwnPassword(page, STAFF.newPassword, STAFF.ownPassword2)
    watch.expectClean()
  })

  test('audit log shows those actions', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/admin/audit')
    await settle(page)
    const table = page.getByRole('table', { name: 'Audit log' })
    for (const action of ['user.create', 'user.reset_password_denied', 'user.reset_password', 'auth.login_failed']) {
      await page.getByLabel('Filter by action').fill(action)
      await settle(page)
      await expect(table.locator('tbody tr').first(), action).toBeVisible()
      for (const t of await table.locator('tbody td:nth-child(3)').allInnerTexts()) expect(t).toContain(action)
    }
    await page.getByLabel('Filter by action').fill('user.create')
    await settle(page)
    // Plain-English action; the details (who was created) open on click.
    await expect(table.getByText('Created a staff account', { exact: true }).first()).toBeVisible()
    let found = false
    const buttons = table.getByRole('button', { name: /^\d+ details?$/ })
    for (let i = 0; i < (await buttons.count()) && !found; i++) {
      await buttons.nth(i).click()
      found = (await page.getByRole('dialog').getByText(STAFF.username, { exact: true }).count()) > 0
      await page.keyboard.press('Escape')
    }
    expect(found, `a user.create entry for ${STAFF.username}`).toBe(true)
    watch.expectClean()
  })
})
