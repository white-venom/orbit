// Orbit Setup (Phase 2b): make an install code (shown once, with a QR code), the public /get page without signing in
// (light and dark, 375 px, axe), Orbit Setup's own API calls (info + enroll, as the EXE does them), Pending with the
// details and the requested room, approval, and the device page's PC details with the consent.
import { expect, test, type Browser, type Page } from '@playwright/test'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

// The e2e backend serves Orbit Setup.exe from its installer folder (e2e/serve-backend.mjs).
const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const INSTALLER_DIR = join(tmpdir(), 'orbit-e2e', `agent-installer-${API_PORT}`)
const EXE = 'Orbit-Setup-1.0.0.exe'

interface Pending {
  id: number
  hostname: string
  serial: string
  type: string
  discovered_by: string
  alias: string | null
}

async function bothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(300)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** A browser page with no Orbit sign-in (the PC being set up). */
async function anonymousPage(browser: Browser, baseURL: string | undefined) {
  const context = await browser.newContext({ baseURL, timezoneId: 'Asia/Kolkata', locale: 'en-IN' })
  return { context, page: await context.newPage() }
}

test.describe('Orbit Setup', () => {
  test.beforeAll(() => {
    mkdirSync(INSTALLER_DIR, { recursive: true })
    writeFileSync(join(INSTALLER_DIR, EXE), Buffer.alloc(300_000, 77))
  })
  test.afterAll(() => rmSync(join(INSTALLER_DIR, EXE), { force: true }))

  test('code → download page → Setup → Pending → approved PC with its details and consent', async ({ page, browser, baseURL }) => {
    await apiLogin(page)
    const watch = watchPage(page)

    // ---- Install codes: make one ----
    await page.goto('/admin/install-codes')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Install codes', level: 1 })).toBeVisible()
    await expect(page.getByText('New PCs in Head Office')).toBeVisible() // the demo code
    await bothThemes(page, 'install codes page')
    await expectEnglishOnly(page, 'install codes page')

    await page.getByRole('button', { name: 'Make a code' }).first().click()
    const make = page.getByRole('dialog', { name: 'Make an install code' })
    await make.getByLabel('Name').fill('E2E room PCs')
    await make.getByLabel('Branch').selectOption({ label: 'Head Office' })
    await make.getByLabel('Room').selectOption({ label: 'Sales' })
    await make.getByLabel('Number of PCs').fill('5')
    await make.getByRole('button', { name: 'Make code' }).click()

    const shown = page.getByRole('dialog', { name: 'Install code: E2E room PCs' })
    await expect(shown).toBeVisible()
    const code = (await shown.getByTestId('new-install-code').innerText()).trim()
    expect(code).toMatch(/^[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{2}$/)
    const origin = new URL(page.url()).origin
    const link = `${origin}/get#code=${code}`
    await expect(shown.getByRole('textbox', { name: 'the link with the code' })).toHaveValue(link)
    await expect(shown.getByRole('img', { name: `QR code of ${link}` })).toBeVisible()
    await expect(shown).toContainText('Head Office → Sales')
    await bothThemes(page, 'new install code dialog')
    await shown.getByRole('button', { name: 'Done' }).click()
    await expect(shown).toHaveCount(0)
    // In the list: never the code itself, only its last 2 characters.
    const row = page.getByRole('row', { name: /E2E room PCs/ })
    await expect(row).toContainText(`…${code.slice(-2)}`)
    await expect(row).toContainText('Active')
    await expect(row).toContainText('0 of 5 PCs')
    await expect(page.getByText(code)).toHaveCount(0)

    // ---- The public page on the PC: no sign-in ----
    const anon = await anonymousPage(browser, baseURL)
    const pc = anon.page
    const pcWatch = watchPage(pc)
    await pc.goto(`/get#code=${code}`)
    await settle(pc)
    await expect(pc.getByRole('heading', { name: 'Install Orbit on this PC', level: 1 })).toBeVisible()
    await expect(pc.getByTestId('install-code')).toHaveText(code)
    await expect(pc.getByText('Orbit Setup.exe · 300 kB · version 1.0.0')).toBeVisible()
    for (const step of ['Download Orbit Setup', '“Windows protected your PC”', 'Click Yes on the admin prompt', "Type the code and the PC's details"])
      await expect(pc.getByRole('heading', { name: step, level: 3 })).toBeVisible()
    await pc.getByText('What can IT see and do on this PC?').click()
    await expect(pc.getByText('It never records what you type.')).toBeVisible()
    const [file] = await Promise.all([pc.waitForEvent('download'), pc.getByRole('link', { name: 'Download Orbit Setup' }).click()])
    expect(file.suggestedFilename()).toBe('Orbit Setup.exe')
    await bothThemes(pc, 'public download page')
    await expectEnglishOnly(pc, 'public download page')
    await pc.setViewportSize({ width: 375, height: 800 })
    await expectNoOverflow(pc, 'public download page at 375 px')
    await expectA11y(pc, 'public download page at 375 px')
    pcWatch.expectClean()

    // ---- Orbit Setup.exe's calls, as the EXE makes them (no session) ----
    const pending = ((await (await page.request.get('/api/devices/pending')).json()).items as Pending[]).filter(
      (d) => d.type !== 'unknown' && d.discovered_by === 'agent',
    )
    // Pending agent PCs: these demo PCs when still pending, else other plain or RDP-connected PCs (never the shared PC
    // / server guesses that later spec files approve themselves). features.spec approves 4 of the 6 demo PCs before
    // this file runs, so two are enough; a third, when left, shows two PCs going to two different rooms.
    const preferred = ['HO-R3-PC16', 'LAPTOP-SALES04', 'HO-R2-PC26']
    const [first, second, third] = [
      ...preferred.flatMap((h) => pending.filter((d) => d.hostname === h)),
      ...pending.filter((d) => !preferred.includes(d.hostname) && !d.alias && ['pc', 'rdp_client'].includes(d.type)),
    ] as (Pending | undefined)[]
    expect(first && second, 'two pending demo PCs').toBeTruthy()
    if (!first || !second) return
    const info = await pc.request.get(`/api/setup/info?code=${encodeURIComponent(code)}`)
    expect(info.status()).toBe(200)
    const body = await info.json()
    expect(body.branches).toHaveLength(1)
    expect(body.branches[0].rooms.map((r: { name: string }) => r.name)).toEqual(['Sales'])
    const room = body.defaults.room_id as number
    const branch = body.defaults.branch_id as number
    // Orbit Setup 0.2.6 sends the PC's update identity (update-id.txt) with enroll; the first enroll of a PC claims it.
    const identity = (d: Pending) => ({ Authorization: `Orbit-Agent ${(d.id.toString(16) + 'e2e0').padEnd(64, 'a')}` })
    const enroll = (d: Pending, alias: string, extra: Record<string, unknown> = {}) =>
      pc.request.post('/api/setup/enroll', {
        headers: identity(d),
        data: {
          code,
          device_key: d.serial, // demo agent PCs: the device key is the serial
          hostname: d.hostname,
          alias,
          branch_id: branch,
          room_id: room,
          assigned_user: 'Neha Verma',
          department: 'Sales',
          asset_tag: 'HO-AST-0777',
          consent: { accepted: true, name: 'Neha Verma', version: body.consent.version },
          ...extra,
        },
      })
    const refused = await enroll(first, 'Front desk', { consent: { accepted: false, name: 'Neha Verma', version: body.consent.version } })
    expect(refused.status()).toBe(422)
    expect((await refused.json()).code).toBe('consent_required')
    const ok = await enroll(first, 'Front desk')
    expect(ok.status()).toBe(200)
    expect((await ok.json()).state).toBe('pending')
    // More PCs with the demo code (any Head Office room), asking for different rooms.
    const demo = await (await pc.request.get('/api/setup/info?code=DEM-0RB-1T')).json()
    const hoRooms = demo.branches[0].rooms as { id: number; name: string }[]
    const itRoom = hoRooms.find((r) => r.name === 'IT')!
    const accounts = hoRooms.find((r) => r.name === 'Accounts')!
    const asked: [Pending, { id: number; name: string }][] = [[second, itRoom], ...(third ? [[third, accounts] as [Pending, typeof accounts]] : [])]
    for (const [d, r] of asked) {
      const res = await pc.request.post('/api/setup/enroll', {
        headers: identity(d),
        data: {
          code: 'DEM-0RB-1T',
          device_key: d.serial,
          hostname: d.hostname,
          alias: `${r.name} PC`,
          branch_id: demo.branches[0].id,
          room_id: r.id,
          consent: { accepted: true, name: 'Asha', version: demo.consent.version },
        },
      })
      expect(res.status()).toBe(200)
    }
    await anon.context.close()

    // ---- Pending: the details, the consent and the requested room ----
    await page.goto('/pending')
    await settle(page)
    const pendingRow = page.getByRole('row', { name: /Front desk/ })
    await expect(pendingRow).toContainText(first.hostname)
    await expect(pendingRow).toContainText('Neha Verma · Sales · HO-AST-0777')
    await expect(pendingRow).toContainText('Consent given')
    await expect(pendingRow).toContainText('Requested in Orbit Setup: Head Office → Sales')
    await page.getByLabel(`Select ${first.hostname}`).check()
    await expect(page.getByRole('combobox', { name: 'Room' })).toHaveValue(String(room))
    await expect(page.getByText('Suggested: the room asked for in Orbit Setup')).toBeVisible()
    await bothThemes(page, 'pending with an Orbit Setup PC')
    await page.getByRole('button', { name: 'Approve to room' }).click()
    await expect(page.getByText('1 device approved')).toBeVisible()

    // PCs that asked for (different) rooms: each goes to its own.
    for (const [d] of asked) await page.getByLabel(`Select ${d.hostname}`).check()
    if (asked.length > 1) {
      // Different rooms: no single room to pre-select, one button sends each PC to its own.
      await expect(page.getByRole('combobox', { name: 'Room' })).toHaveValue('')
      await page.getByRole('button', { name: 'Approve to requested rooms' }).click()
    } else {
      // One PC: its requested room is pre-selected for "Approve to room".
      await expect(page.getByRole('combobox', { name: 'Room' })).toHaveValue(String(itRoom.id))
      await page.getByRole('button', { name: 'Approve to room' }).click()
    }
    await expect(page.getByText(asked.length > 1 ? `${asked.length} devices approved` : '1 device approved').last()).toBeVisible()
    for (const [d, r] of asked) {
      const dev = await (await page.request.get(`/api/devices/${d.id}`)).json()
      expect([dev.state, dev.room_id, dev.alias]).toEqual(['approved', r.id, `${r.name} PC`])
    }

    // ---- The device page: PC details with the consent ----
    await page.goto(`/devices/${first.id}`)
    await settle(page)
    const card = page.getByTestId('pc-details')
    await expect(card).toContainText('Front desk')
    await expect(card).toContainText(first.hostname)
    await expect(card).toContainText('HO-AST-0777')
    await expect(card).toContainText('Agreed at install')
    await expect(card).toContainText('Neha Verma')
    await expect(card).toContainText('From Orbit Setup')
    await bothThemes(page, 'device page with PC details')

    // Edit on the dashboard.
    await page.getByRole('button', { name: 'Edit details' }).click()
    const edit = page.getByRole('dialog', { name: `Details of ${first.hostname}` })
    await edit.getByLabel('Name', { exact: true }).fill('Reception desk')
    await edit.getByRole('button', { name: 'Save' }).click()
    await expect(edit).toHaveCount(0)
    await expect(card).toContainText('Reception desk')
    const found = await (await page.request.get('/api/devices?q=reception')).json()
    expect(found.items.map((d: { id: number }) => d.id)).toEqual([first.id])
    watch.expectClean()
  })

  test('the download page without a code, and without Orbit Setup on the server', async ({ browser, baseURL }) => {
    rmSync(join(INSTALLER_DIR, EXE), { force: true })
    const { context, page } = await anonymousPage(browser, baseURL)
    const watch = watchPage(page)
    await page.goto('/get')
    await settle(page)
    await expect(page.getByText('No code in this link. Ask IT for an install code.', { exact: false })).toBeVisible()
    await expect(page.getByText('Orbit Setup is not on this server yet.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Download Orbit Setup' })).toBeDisabled()
    await bothThemes(page, 'download page without a code')
    await context.close()
    watch.expectClean()
    writeFileSync(join(INSTALLER_DIR, EXE), Buffer.alloc(300_000, 77))
  })
})
