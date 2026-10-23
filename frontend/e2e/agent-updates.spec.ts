// Admin → Agent updates (super admins only): published versions, a staged rollout to picked test PCs, pause and
// resume, a signed rollback with a smaller share that is then widened, device states with their reasons, the
// agent API contract, audit entries, and staff access (hidden + 403). axe in light and dark, 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage, openAllSections } from './helpers'

async function bothThemes(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

interface PageData {
  rollouts: { id: number; version: string; kind: string; target: string; percent: number; paused: boolean; target_ids: number[]; devices_pending?: number }[]
  devices: { device_id: number; hostname: string; state: string }[]
}

async function pageData(page: Page): Promise<PageData> {
  const r = await page.request.get('/api/agent-updates')
  expect(r.status()).toBe(200)
  return (await r.json()) as PageData
}

test.describe('agent updates', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('roll out to test PCs, pause, resume, roll back and widen', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/')
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Agent updates' }).click()
    await expect(page).toHaveURL(/\/admin\/agent-updates$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Agent updates' })).toBeVisible()
    await settle(page)

    await openAllSections(page)
    const versions = page.getByRole('table', { name: 'Published agent versions' })
    await expect(versions.getByRole('row', { name: /0\.2\.0/ })).toContainText('Latest')
    await expect(versions.getByRole('button', { name: 'Roll back to 0.1.0' })).toBeVisible()
    await expect(versions.getByRole('button', { name: 'Roll back to 0.2.0' })).toHaveCount(0)

    // A failed device explains itself (click, not hover).
    const devices = page.getByRole('table', { name: 'Agent update status per device' })
    await devices.getByRole('button', { name: /^Failed\. Show details for/ }).first().click()
    await expect(page.getByRole('dialog').getByText('Zabbix Agent 2 did not start', { exact: false })).toBeVisible()
    await page.keyboard.press('Escape')

    await bothThemes(page, 'agent updates page')
    await expectEnglishOnly(page, 'agent updates page')
    await screenshot(page, 'agent-updates-1440-light')

    // ---- roll out 0.2.0 to two picked test PCs
    await versions.getByRole('button', { name: 'Roll out 0.2.0' }).click()
    const dlg = page.getByRole('dialog', { name: 'Roll out 0.2.0' })
    await expect(dlg).toBeVisible()
    // Request 118: the dialog suggests the next stage from this version's earlier rollouts (the demo data has some),
    // and stage 1 picks two test PCs. This test picks its own: clear first.
    await dlg.getByRole('button', { name: '1. Two test PCs' }).click()
    await expect(dlg.getByRole('button', { name: '1. Two test PCs' })).toHaveAttribute('aria-pressed', 'true')
    await expect(dlg.getByText('2 picked')).toBeVisible()
    await dlg.getByLabel('Who gets it').selectOption('rooms')
    await dlg.getByLabel('Who gets it').selectOption('devices')
    await dlg.getByRole('button', { name: 'Start rollout' }).click()
    await expect(dlg.getByRole('alert')).toHaveText('Pick at least one device')
    const picks = dlg.getByRole('group', { name: 'Devices' }).getByRole('checkbox')
    await picks.nth(3).click()
    await picks.nth(4).click()
    await expect(dlg.getByText('2 picked')).toBeVisible()
    await bothThemes(page, 'roll out dialog')
    await dlg.getByRole('button', { name: 'Start rollout' }).click()
    // Pushing code to PCs asks "confirm it's you" once; it then holds for 5 minutes (resume, rollback, widen).
    watch.allow(/^\/api\/agent-updates\/rollouts$/, 403)
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(confirm).toBeHidden()
    await expect(dlg).toHaveCount(0)
    await expect(page.getByRole('status').filter({ hasText: 'Rollout of 0.2.0 started' })).toBeVisible()
    let data = await pageData(page)
    const mine = data.rollouts[0]
    expect(mine).toMatchObject({ version: '0.2.0', kind: 'update', target: 'devices', percent: 100, paused: false })
    expect(mine.target_ids).toHaveLength(2)
    for (const id of mine.target_ids) expect(data.devices.find((d) => d.device_id === id)?.state).toBe('pending')

    // ---- pause and resume (newest rollout is the first row)
    const rollouts = page.getByRole('table', { name: 'Agent rollouts' })
    await rollouts.getByRole('button', { name: 'Pause the 0.2.0 rollout' }).first().click()
    await expect(rollouts.getByRole('button', { name: 'Resume the 0.2.0 rollout' }).first()).toBeVisible()
    await expect(rollouts.getByRole('row').nth(1)).toContainText('Paused')
    data = await pageData(page)
    expect(data.rollouts[0].paused).toBe(true)
    for (const id of mine.target_ids) expect(data.devices.find((d) => d.device_id === id)?.state).toBe('paused')
    await rollouts.getByRole('button', { name: 'Resume the 0.2.0 rollout' }).first().click()
    // Finished and superseded rollouts have no Pause button, so only the new one is sure to have it again.
    await expect(rollouts.getByRole('row').nth(1).getByRole('button', { name: 'Pause the 0.2.0 rollout' })).toBeVisible()
    await expect(rollouts.getByRole('button', { name: 'Resume the 0.2.0 rollout' })).toHaveCount(0)

    // ---- signed rollback to 0.1.0 for a quarter of all devices, then widen to all
    await versions.getByRole('button', { name: 'Roll back to 0.1.0' }).click()
    const rb = page.getByRole('dialog', { name: 'Roll back to 0.1.0' })
    await expect(rb.getByLabel('Who gets it')).toHaveValue('all')
    await rb.getByLabel('Share of these devices').selectOption('25')
    await bothThemes(page, 'roll back dialog')
    await rb.getByRole('button', { name: 'Start rollback' }).click()
    await expect(rb).toHaveCount(0)
    await expect(rollouts.getByRole('row').nth(1)).toContainText('Rollback')
    await expect(rollouts.getByRole('row').nth(1)).toContainText('25%')
    await rollouts.getByRole('button', { name: 'Change the share of the 0.1.0 rollout' }).click()
    const share = page.getByRole('dialog', { name: 'Change the share of 0.1.0' })
    await share.getByLabel('Share of these devices').selectOption('100')
    await share.getByRole('button', { name: 'Save share' }).click()
    await expect(share).toHaveCount(0)
    await expect(rollouts.getByRole('row').nth(1)).toContainText('100%')
    data = await pageData(page)
    expect(data.rollouts[0]).toMatchObject({ version: '0.1.0', kind: 'rollback', target: 'all', percent: 100 })

    // ---- request 150: a rollout that also covers PCs still in Pending says how many, with a link to that list
    const waiting = data.rollouts[0].devices_pending ?? 0
    expect(waiting, 'the demo data has PCs in Pending').toBeGreaterThan(0)
    const progress = rollouts.getByRole('row').nth(1)
    await expect(progress).toContainText(`(${waiting} waiting in Pending)`)
    await expect(progress.getByRole('link', { name: 'waiting in Pending' })).toHaveAttribute('href', '/pending')

    // ---- 375 px
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'agent updates 375px')
    await expectA11y(page, 'agent updates 375px')
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'))
    await screenshot(page, 'agent-updates-1440-dark')
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))

    // ---- every change is in the audit log
    const audit = await page.request.get('/api/audit', { params: { action: 'agent_update', limit: 50 } })
    const actions = ((await audit.json()) as { items: { action: string }[] }).items.map((a) => a.action)
    for (const a of ['agent_update.rollout', 'agent_update.pause', 'agent_update.resume', 'agent_update.rollback', 'agent_update.percent'])
      expect(actions, a).toContain(a)
    watch.expectClean()
  })

  test('the agent API: identity header required, demo packages are never offered', async ({ page }) => {
    const data = await pageData(page)
    const dev = await (await page.request.get(`/api/devices/${data.devices[0].device_id}`)).json()
    const params = { device_key: dev.serial as string, version: '0.1.0' }
    const anon = await page.request.get('/api/agent/update-check', { params })
    expect(anon.status()).toBe(401)
    const ok = await page.request.get('/api/agent/update-check', {
      params,
      headers: { Authorization: `Orbit-Agent ${'e2'.repeat(32)}` },
    })
    expect(ok.status()).toBe(200)
    const body = await ok.json()
    expect(body.update).toBe(false)
    expect(['package_missing', 'no_rollout', 'up_to_date', 'paused', 'newer_installed']).toContain(body.reason)
    expect(body).not.toHaveProperty('rollouts')
  })

  test('staff never see agent updates', async ({ page }) => {
    const username = `updstaff${Date.now() % 100000}`
    const created = await page.request.post('/api/users', {
      data: {
        username,
        full_name: 'Update Staff',
        designation: 'IT',
        role: 'staff',
        password: 'staff-password-1',
        permissions: ['devices.view', 'devices.manage', 'rdp.view', 'audit.view'],
        scope: { all: true, branch_ids: [], room_ids: [] },
      },
    })
    expect(created.status()).toBe(201)
    await apiLogin(page, username, 'staff-password-1')
    const changed = await page.request.post('/api/auth/change-password', {
      data: { current_password: 'staff-password-1', new_password: 'staff-password-2' },
    })
    expect(changed.status()).toBe(204)
    await apiLogin(page, username, 'staff-password-2')
    const watch = watchPage(page)
    await page.goto('/')
    await settle(page)
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Agent updates' })).toHaveCount(0)
    await page.goto('/admin/agent-updates')
    await expect(page.getByText("You don't have access to this page")).toBeVisible()
    expect((await page.request.get('/api/agent-updates')).status()).toBe(403)
    expect((await page.request.post('/api/agent-updates/rollouts', { data: { version: '0.2.0', target: 'all' } })).status()).toBe(403)
    await expectA11y(page, 'agent updates, staff')
    watch.expectClean()
  })
})
