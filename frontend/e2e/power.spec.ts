// Power (Phase 2 step 4), demo mode: the device's Power menu (restart with a warning, a refused shared PC that a
// super admin forces, "never switch off"), and the Power schedules page (add with a room and an exclusion, preview,
// run now, edit, delete). axe light + dark, 375 px.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const suffix = Date.now().toString().slice(-5)
const NAME = `E2E evening ${suffix}`
const SHARED_PC = 'HO-R1-SPC01' // a Windows Server desktop with 3 users (demo): always refused

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** Signs in and confirms it's you through the API, so the control actions don't ask for the password here. */
async function signIn(page: Page) {
  await apiLogin(page)
  expect((await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })).status()).toBe(200)
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get('/api/devices', { params: { q: hostname, state: 'approved' } })
  const items = (await res.json()).items as { id: number; hostname: string }[]
  const d = items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

/** An office PC the power rules allow right now (the demo varies who is logged in over the day). */
async function freePc(page: Page): Promise<{ id: number; hostname: string }> {
  const res = await page.request.get('/api/devices', { params: { type: 'pc', state: 'approved', q: 'HO-R2-PC', limit: 25 } })
  for (const d of (await res.json()).items as { id: number; hostname: string }[]) {
    const info = await (await page.request.get(`/api/devices/${d.id}/power`)).json()
    if (info.linked && !info.refusals.restart && !info.skips.restart) return d
  }
  throw new Error('no office PC the power rules allow')
}

test.describe.configure({ mode: 'serial' })

test.describe('power', () => {
  test('restart with a warning; a refused shared PC; never switch off', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await signIn(page)
    const pc = await freePc(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)

    await page.getByRole('button', { name: 'Power', exact: true }).click()
    const menu = page.getByRole('menu')
    for (const item of ['Restart', 'Shut down', 'Sleep', 'Wake', 'Stop a pending restart or shutdown'])
      await expect(menu.getByRole('menuitem', { name: item, exact: true })).toBeVisible()
    await expect(menu.getByRole('menuitemcheckbox', { name: 'Never switch off' })).toHaveAttribute('aria-checked', 'false')
    await bothThemes(page, 'power menu')
    await menu.getByRole('menuitem', { name: 'Restart', exact: true }).click()

    const dialog = page.getByRole('dialog', { name: `Restart ${pc.hostname}?` })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Warning before')).toHaveValue('5')
    await expect(dialog.getByText('IT will restart this PC in 5 minutes. Save your work.', { exact: false })).toBeVisible()
    await bothThemes(page, 'restart dialog')
    await expectEnglishOnly(page, 'restart dialog')
    await screenshot(page, 'power-restart-1440-light')
    await dialog.getByLabel('Warning before').selectOption('2')
    await dialog.getByRole('button', { name: 'Restart in 2 min' }).click()
    await expect(dialog.getByText(`Restart of ${pc.hostname} started`)).toBeVisible()
    await expect(dialog.getByRole('link', { name: 'Open the job' })).toHaveAttribute('href', /\/control\/jobs\/\d+$/)
    // The toast too (outside the open dialog, so hidden from the accessibility tree meanwhile).
    await expect(page.locator('[role="status"]').filter({ hasText: `Restart of ${pc.hostname} started` })).toBeVisible()
    await dialog.getByRole('button', { name: 'Close' }).first().click()
    const audit = await (await page.request.get('/api/audit', { params: { action: 'power.restart' } })).json()
    expect(audit.total).toBeGreaterThan(0)

    // "Never switch off": on (a badge shows), then off again.
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Never switch off' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${pc.hostname} is marked never switch off` })).toBeVisible()
    await expect(page.getByText('Never switch off', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    await expect(page.getByRole('menuitemcheckbox', { name: 'Never switch off' })).toHaveAttribute('aria-checked', 'true')
    await page.getByRole('menuitemcheckbox', { name: 'Never switch off' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${pc.hostname} can be switched off again` })).toBeVisible()

    // The shared PC: refused with the reason; a super admin can force it.
    const shared = await deviceId(page, SHARED_PC)
    await page.goto(`/devices/${shared}`)
    await settle(page)
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Shut down', exact: true }).click()
    const sd = page.getByRole('dialog', { name: `Shut down ${SHARED_PC}?` })
    await expect(sd.getByText('3 users are logged in (shared PC)', { exact: false })).toBeVisible()
    await expect(sd.getByRole('button', { name: 'Shut down in 5 min' })).toBeDisabled()
    await bothThemes(page, 'refused dialog')
    await screenshot(page, 'power-refused-1440-light')
    await sd.getByRole('checkbox', { name: /Force it anyway/ }).click()
    await sd.getByRole('button', { name: 'Force: shut down in 5 min' }).click()
    await expect(sd.getByText(`Shutdown of ${SHARED_PC} started (forced)`)).toBeVisible()
    const forced = await (await page.request.get('/api/audit', { params: { action: 'power.shutdown' } })).json()
    expect(forced.items[0].detail).toMatchObject({ forced: true, overrode: '3 users are logged in (shared PC)' })
    watch.expectClean()
  })

  test('the power dialog fits 375 px', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await signIn(page)
    const shared = await deviceId(page, SHARED_PC)
    await page.goto(`/devices/${shared}`)
    await settle(page)
    await page.getByRole('button', { name: 'Power', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Wake', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: `Wake ${SHARED_PC}?` })
    await expect(dialog.getByText('Wake-on-LAN works once the PC’s BIOS and network card allow it', { exact: false })).toBeVisible()
    await expectNoOverflow(page, 'wake dialog 375px')
    const box = await dialog.boundingBox()
    expect(box && box.x >= 0 && box.x + box.width <= 375, 'dialog inside the screen').toBe(true)
    await bothThemes(page, 'wake dialog 375px')
    await screenshot(page, 'power-wake-375-light')
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    watch.expectClean()
  })

  test('power schedules: add, preview, run now, edit, delete', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await signIn(page)
    await page.goto('/control/power')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Power schedules' })).toBeVisible()

    await page.getByRole('button', { name: 'Add schedule' }).first().click()
    const add = page.getByRole('dialog', { name: 'Add power schedule' })
    await expect(add).toBeVisible()
    await add.getByLabel('Name').fill(NAME)
    await expect(add.getByLabel('Time (India time)')).toHaveValue('21:00')
    for (const day of ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'])
      await expect(add.getByRole('button', { name: day, exact: true })).toHaveAttribute('aria-pressed', 'true')
    // Nothing picked yet: the form says so.
    await add.getByRole('button', { name: 'Add schedule' }).click()
    await expect(add.getByText('Pick at least one room')).toBeVisible()
    await add.getByRole('checkbox', { name: /^Accounts/ }).click()
    await expect(add.getByText('Pick at least one room')).toHaveCount(0)
    await add.getByLabel('Leave out these devices').fill('HO-R1-PC0')
    await add.getByRole('checkbox', { name: /^HO-R1-PC01/ }).click()
    await expect(add.getByRole('list', { name: 'Leave out these devices: picked' })).toContainText('HO-R1-PC01')
    await bothThemes(page, 'add schedule dialog')
    await expectEnglishOnly(page, 'add schedule dialog')
    await screenshot(page, 'power-schedule-add-1440-light')
    await add.getByRole('button', { name: 'Add schedule' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} added` })).toBeVisible()
    const row = page.getByRole('table', { name: 'Power schedules' }).locator('tbody tr', { hasText: NAME })
    await expect(row).toContainText('Mon–Fri at 21:00')
    await expect(row).toContainText('Head Office / Accounts (1 excluded)')
    await bothThemes(page, 'power schedules page')
    await screenshot(page, 'power-schedules-1440-light')

    // Preview: the exclusion is left out, the shared PC is refused.
    await row.getByRole('button', { name: `Preview ${NAME}` }).click()
    const preview = page.getByRole('dialog', { name: `Preview ${NAME}` })
    await expect(preview.getByRole('list', { name: 'Left out' })).toContainText('Excluded in this schedule')
    await expect(preview.getByRole('list', { name: 'Refused by the power rules' })).toContainText(SHARED_PC)
    await bothThemes(page, 'preview dialog')
    await preview.getByRole('button', { name: 'Close' }).first().click()

    // Run now: a job, linked.
    await row.getByRole('button', { name: `Run ${NAME} now` }).click()
    const run = page.getByRole('dialog', { name: `Run ${NAME} now?` })
    await run.getByRole('button', { name: 'Run now' }).click()
    await expect(run.getByText('Started')).toBeVisible()
    await expect(run.getByRole('link', { name: 'Open the job' })).toHaveAttribute('href', /\/control\/jobs\/\d+$/)
    await run.getByRole('button', { name: 'Close' }).first().click()
    await expect(row).toContainText('Run now · job #')

    // Edit: restart on weekends.
    await row.getByRole('button', { name: `Edit ${NAME}` }).click()
    const edit = page.getByRole('dialog', { name: `Edit ${NAME}` })
    await edit.getByLabel('Action').selectOption('restart')
    for (const day of ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']) await edit.getByRole('button', { name: day, exact: true }).click()
    await edit.getByRole('button', { name: 'Save changes' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} saved` })).toBeVisible()
    await expect(row).toContainText('Restart')
    await expect(row).toContainText('Weekends at 21:00')

    // Delete.
    await row.getByRole('button', { name: `Delete ${NAME}` }).click()
    await page.getByRole('dialog', { name: `Delete ${NAME}?` }).getByRole('button', { name: 'Delete schedule' }).click()
    await expect(page.getByRole('status').filter({ hasText: `${NAME} deleted` })).toBeVisible()
    await expect(row).toHaveCount(0)
    watch.expectClean()
  })

  test('power schedules at 375 px', async ({ page }) => {
    const watch = watchPage(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 375, height: 812 })
    await signIn(page)
    // A paused schedule with a long name, so the table has a real row to fit.
    const tree = (await (await page.request.get('/api/tree')).json()) as { rooms: { id: number; name: string }[] }[]
    const accounts = tree.flatMap((b) => b.rooms).find((r) => r.name === 'Accounts')
    expect(accounts, 'the demo Accounts room').toBeTruthy()
    const long = `${NAME} for the whole accounts room`
    const created = await page.request.post('/api/power/schedules', {
      data: {
        name: long,
        action: 'shutdown',
        time_ist: '21:00',
        days: ['mon', 'tue', 'wed', 'thu', 'fri'],
        target: 'rooms',
        target_ids: [accounts!.id],
        exclude_device_ids: [],
        warn_minutes: 5,
        skip_if_user_active: true,
        enabled: false,
      },
    })
    expect(created.status(), await created.text()).toBe(201)
    const scheduleId = (await created.json()).id as number

    await page.goto('/control/power')
    await settle(page)
    const table = page.getByRole('table', { name: 'Power schedules' })
    const row = table.locator('tbody tr', { hasText: long })
    // Phones: name, its sub-lines (action and time, devices), a Paused badge and the action buttons; no squeezed headers.
    await expect(row.getByText('Shut down · Mon–Fri at 21:00')).toBeVisible()
    await expect(row.getByText('Paused').first()).toBeVisible() // the badge under the name (the Status column is hidden)
    await expect(table.getByRole('columnheader', { name: 'Status' })).toBeHidden()
    await expect(row.getByRole('button', { name: `Delete ${long}` })).toBeVisible()
    await expect(table.getByRole('columnheader', { name: 'Devices' })).toBeHidden()
    const fits = await table.evaluate((t) => t.parentElement!.scrollWidth <= t.parentElement!.clientWidth)
    expect(fits, 'the table fits the card without scrolling sideways').toBe(true)
    await expectNoOverflow(page, 'power schedules 375px')
    await bothThemes(page, 'power schedules 375px')
    await screenshot(page, 'power-schedules-375-light')

    await page.getByRole('button', { name: 'Add schedule' }).first().click()
    const add = page.getByRole('dialog', { name: 'Add power schedule' })
    await expect(add).toBeVisible()
    // Room counts are the devices a schedule can switch (with the Orbit agent), not every device in the room.
    await expect(add.getByRole('checkbox', { name: /^Accounts/ })).toBeVisible()
    await expect(add.getByText(/^\S+ · \d+ devices? with the Orbit agent$/).first()).toBeVisible()
    await expectNoOverflow(page, 'add schedule dialog 375px')
    await bothThemes(page, 'add schedule dialog 375px')
    await screenshot(page, 'power-schedule-add-375-light')
    await add.getByRole('button', { name: 'Cancel' }).click()
    expect((await page.request.delete(`/api/power/schedules/${scheduleId}`)).status()).toBe(204)
    watch.expectClean()
  })
})
