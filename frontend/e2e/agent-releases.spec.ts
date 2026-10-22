// Admin → Agent updates → Releases (super admins): upload a signed release (a tampered one is refused, the same one
// again is "already uploaded"), the release history with badges, "Use for new installs" and its fallback when the
// chosen zip is gone, per-version download and 1-hour link, the audit log. axe in light and dark, 375 px, English only.
// The e2e backend (serve-backend.mjs) trusts a throw-away test key and has bundles signed with it.
import { expect, test, type Locator, type Page } from '@playwright/test'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, openAllSections, screenshot, settle, watchPage } from './helpers'

const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const E2E_DIR = join(tmpdir(), 'orbit-e2e')
const RELEASE_FILES = join(E2E_DIR, `release-files-${API_PORT}`)
const UPLOADED = join(E2E_DIR, `agent-releases-${API_PORT}`, 'installers')
const HOST_INSTALLERS = join(E2E_DIR, `agent-installer-${API_PORT}`)
const GOOD = join(RELEASE_FILES, 'Orbit-Release-0.0.7.zip')
const TAMPERED = join(RELEASE_FILES, 'Orbit-Release-0.0.8-tampered.zip')
const HOST_ZIP = 'Orbit-Agent-Installer-0.0.5.zip'

async function bothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(300)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

async function installerInUse(page: Page): Promise<{ version: string | null; warning: string | null }> {
  const r = await page.request.get('/api/agent-installer')
  expect(r.status()).toBe(200)
  return (await r.json()) as { version: string | null; warning: string | null }
}

function row(table: Locator, version: string): Locator {
  return table.getByRole('row').filter({ has: table.page().getByText(version, { exact: true }) })
}

test.describe('agent releases', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test.afterAll(() => {
    // Leave no installer behind for the other specs (install-agent.spec.ts expects none, then only its own).
    for (const f of ['Orbit-Agent-Installer-0.0.7.zip', 'Orbit-Agent-Installer-0.0.7.release.json', 'Orbit-Agent-Installer-0.0.7.release.sig'])
      rmSync(join(UPLOADED, f), { force: true })
    rmSync(join(HOST_INSTALLERS, HOST_ZIP), { force: true })
  })

  test('upload, refuse a tampered release, history, use for new installs, download and link', async ({ page }) => {
    const watch = watchPage(page)
    // An installer copied the old way (no signed release): Orbit Setup refuses it, the history says "Not signed".
    mkdirSync(HOST_INSTALLERS, { recursive: true })
    writeFileSync(join(HOST_INSTALLERS, HOST_ZIP), Buffer.alloc(3000, 5))

    await page.goto('/admin/agent-updates')
    await expect(page.getByRole('heading', { level: 1, name: 'Agent updates' })).toBeVisible()
    await settle(page)
    await openAllSections(page) // the sections are drop-downs (request 145)
    const card = page.getByRole('region', { name: 'Releases' })
    await expect(page.getByText('Orbit checks the signature with the key the PCs trust; it never signs anything itself.').first()).toBeVisible()
    const table = page.getByRole('table', { name: 'Agent releases' })
    await expect(row(table, '0.0.5')).toContainText('Not signed')
    await expect(row(table, '0.0.5')).toContainText('Host publish')
    await expect(row(table, '0.2.0')).toContainText('No installer zip')

    // ---- a tampered release: asks "confirm it's you" once, then refused with a plain reason
    await card.getByRole('button', { name: 'Upload release' }).click() // scoped: the Agent versions section has one too
    const dlg = page.getByRole('dialog', { name: 'Upload release' })
    await expect(dlg).toBeVisible()
    await dlg.getByRole('radio', { name: /Upload a signed release file/ }).check()
    await dlg.getByRole('button', { name: 'Upload' }).click()
    await expect(dlg.getByText('Choose the release file (Orbit-Release-<version>.zip)')).toBeVisible()
    await dlg.getByLabel('Release file', { exact: true }).setInputFiles(TAMPERED)
    await bothThemes(page, 'upload release dialog')
    watch.allow(/^\/api\/agent-updates\/releases\/preflight$/, 403)
    watch.allow(/^\/api\/agent-updates\/releases$/, 422)
    await dlg.getByRole('button', { name: 'Upload' }).click()
    const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
    await confirm.getByLabel('Your password').fill(ADMIN.password)
    await confirm.getByRole('button', { name: 'Confirm' }).click()
    await expect(confirm).toBeHidden()
    await expect(dlg.getByRole('alert')).toContainText('The installer zip does not match release.json')
    await expect(table.getByText('0.0.8', { exact: true })).toHaveCount(0)

    // ---- the signed release (the 5-minute confirmation still holds: no second password)
    await dlg.getByRole('button', { name: 'Back' }).click()
    await dlg.getByLabel('Release file', { exact: true }).setInputFiles(GOOD)
    await expect(dlg).toContainText('agent 0.0.7')
    await dlg.getByRole('button', { name: 'Upload' }).click()
    await expect(dlg.getByRole('status')).toContainText('Release 0.0.7 uploaded and checked.')
    await expect(dlg.getByRole('status')).toContainText('installer SHA-256')
    // Request 142: the upload alone changes nothing (new installs stay on 0.0.5); the admin chooses what comes next.
    await expect(dlg.getByRole('status')).toContainText('Nothing changes on the PCs yet')
    await dlg.getByRole('button', { name: 'Roll out to all PCs' }).click()
    const roll = page.getByRole('dialog', { name: 'Roll out 0.0.7 to all PCs?' })
    await expect(roll).toContainText('PC Helper 0.0.7')
    await expect(roll).toContainText('It pauses by itself')
    await roll.getByRole('button', { name: 'Back' }).click()
    await dlg.getByRole('button', { name: 'Upload only' }).click()
    await expect(dlg).toHaveCount(0)
    expect((await installerInUse(page)).version).toBe('0.0.5')
    // "Always use the newest" again, so the rest of this test sees 0.0.7 as the version for new installs.
    await card.getByRole('button', { name: 'Always use the newest' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'New installs now get the newest installer' })).toBeVisible()

    await openAllSections(page) // Releases was open only because of the warning; it closes by itself once that is gone
    const r7 = row(table, '0.0.7')
    await expect(r7).toContainText('Signed')
    await expect(r7).toContainText('Uploaded here')
    await expect(r7).toContainText('Ready to roll out')
    await expect(r7).toContainText('New installs') // the newest
    await expect(page.getByRole('table', { name: 'Published agent versions' }).getByRole('button', { name: 'Roll out 0.0.7' })).toBeVisible()
    expect((await installerInUse(page)).version).toBe('0.0.7')

    // ---- the same file again: idempotent
    await card.getByRole('button', { name: 'Upload release' }).click()
    await dlg.getByRole('radio', { name: /Upload a signed release file/ }).check()
    await dlg.getByLabel('Release file', { exact: true }).setInputFiles(GOOD)
    await dlg.getByRole('button', { name: 'Upload' }).click()
    await expect(dlg.getByRole('status')).toContainText('Release 0.0.7 was already uploaded. Nothing changed.')
    await dlg.getByRole('button', { name: 'Done' }).click()

    // ---- use the unsigned one for new installs: allowed, with a warning that Orbit Setup refuses it
    await table.getByRole('button', { name: 'Use installer 0.0.5 for new installs' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'New installs now get installer 0.0.5' })).toBeVisible()
    await expect(card.getByText('Check the installer for new installs')).toBeVisible()
    await expect(card).toContainText('Orbit Setup refuses it')
    expect((await installerInUse(page)).version).toBe('0.0.5')
    await card.getByRole('button', { name: 'Always use the newest' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'New installs now get the newest installer (0.0.7)' })).toBeVisible()
    await expect(card.getByText('Check the installer for new installs')).toHaveCount(0)

    // ---- per-version download and 1-hour link (no sign-in needed for the link)
    const download = page.waitForEvent('download')
    await table.getByRole('button', { name: 'Download installer 0.0.7' }).click()
    expect((await download).suggestedFilename()).toBe('Orbit-Agent-Installer-0.0.7.zip')
    await table.getByRole('button', { name: 'Copy a 1-hour link for installer 0.0.7' }).click()
    const linkDlg = page.getByRole('dialog', { name: '1-hour link for installer 0.0.7' })
    await expect(linkDlg).toBeVisible()
    const url = await linkDlg.getByLabel('Link for the PC').inputValue()
    expect(url).toContain('/api/agent-installer/download?token=')
    const anon = await page.context().browser()!.newContext()
    try {
      const got = await anon.request.get(url) // a browser on the PC: no session cookie
      expect(got.status()).toBe(200)
      expect(got.headers()['content-disposition']).toContain('Orbit-Agent-Installer-0.0.7.zip')
    } finally {
      await anon.close()
    }
    await linkDlg.getByRole('button', { name: 'Done' }).click()

    await bothThemes(page, 'agent updates with releases')
    await expectEnglishOnly(page, 'agent updates with releases')
    await screenshot(page, 'agent-releases-1440-light')

    // ---- chosen zip gone: new installs fall back to the newest, with a warning
    // The row with the "New installs" badge has no "Use for new installs" button (QA 2026-10-04): pin 0.0.7 by API
    // (the 5-minute "confirm it's you" still holds).
    await expect(row(table, '0.0.7').getByRole('button', { name: 'Use installer 0.0.7 for new installs' })).toHaveCount(0)
    expect((await page.request.post('/api/agent-updates/installer-version', { data: { version: '0.0.7' } })).status()).toBe(200)
    rmSync(join(UPLOADED, 'Orbit-Agent-Installer-0.0.7.zip'), { force: true })
    await page.reload()
    await settle(page)
    await openAllSections(page)
    await expect(card.getByText('Check the installer for new installs')).toBeVisible()
    await expect(card).toContainText('The installer 0.0.7 chosen for new installs is no longer on the Orbit server.')
    await expect(row(table, '0.0.7')).toContainText('No installer zip')
    const inUse = await installerInUse(page)
    expect(inUse.version).toBe('0.0.5')
    expect(inUse.warning).toContain('0.0.7')
    await card.getByRole('button', { name: 'Always use the newest' }).click()
    await expect(card.getByRole('button', { name: 'Always use the newest' })).toHaveCount(0)

    // ---- 375 px
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    await expectNoOverflow(page, 'agent releases 375px')
    await expectA11y(page, 'agent releases 375px')
    await page.setViewportSize({ width: 1440, height: 900 })

    // ---- every change is in the audit log
    const audit = await page.request.get('/api/audit', { params: { action: 'agent_update', limit: 50 } })
    const entries = ((await audit.json()) as { items: { action: string; detail: Record<string, unknown> }[] }).items
    const actions = entries.map((a) => a.action)
    for (const a of ['agent_update.release_upload', 'agent_update.release_refused', 'agent_update.installer_version']) expect(actions, a).toContain(a)
    expect(entries.find((a) => a.action === 'agent_update.release_refused')?.detail.code).toBe('installer_mismatch')
    watch.expectClean()
  })

  test('the releases API is for super admins only', async ({ browser }) => {
    const anon = await browser.newContext()
    try {
      const base = test.info().project.use.baseURL
      expect((await anon.request.get(`${base}/api/agent-updates/releases`)).status()).toBe(401)
      const up = await anon.request.post(`${base}/api/agent-updates/releases`, {
        data: Buffer.from('PK'),
        headers: { 'Content-Type': 'application/octet-stream' },
      })
      expect(up.status()).toBe(401)
    } finally {
      await anon.close()
    }
  })
})
