// "Install agent": the dialog on an agentless PC (no installer on the server yet, then with one: download,
// 1-hour link, copy buttons), the Pending entry point, the room carried over from an RDP-connected PC record,
// rights, the audit log. Checks axe in light and dark, 375 px, English only.
import { expect, test, type Locator, type Page } from '@playwright/test'
import { mkdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

// The e2e backend reads installer zips from here (e2e/serve-backend.mjs, ORBIT_AGENT_INSTALLER_DIR).
const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const INSTALLER_DIR = join(tmpdir(), 'orbit-e2e', `agent-installer-${API_PORT}`)
const ZIP = 'Orbit-Agent-Installer-0.2.1.zip'
const ZIP_SIZE = 2_500_000

function putZip() {
  mkdirSync(INSTALLER_DIR, { recursive: true })
  writeFileSync(join(INSTALLER_DIR, ZIP), Buffer.alloc(ZIP_SIZE, 7))
}
function removeZips() {
  rmSync(INSTALLER_DIR, { recursive: true, force: true })
}

interface Pc {
  id: number
  hostname: string
  primary_ip: string | null
}

async function agentlessPc(page: Page): Promise<Pc> {
  const res = await page.request.get('/api/devices?type=rdp_client&limit=500')
  const items = (await res.json()).items as (Pc & { discovered_by: string })[]
  const pc = items.find((d) => d.discovered_by === 'rdp' && d.primary_ip)
  expect(pc, 'an agentless RDP-connected PC in the demo data').toBeTruthy()
  return pc!
}

// One Orbit address for a PC on one of the host's LANs, both when its network is not known (or another subnet).
const orbitIpsFor = (ip: string | null) =>
  ip?.startsWith('192.168.72.') ? ['192.168.72.67'] : ip?.startsWith('192.168.5.') ? ['192.168.5.67'] : ['192.168.5.67', '192.168.72.67']
const copyCheckName = (ip: string | null, orbit: string) =>
  orbitIpsFor(ip).length > 1 ? `Copy the network check command for ${orbit}` : 'Copy the network check command'

async function openDialog(page: Page, pc: Pc): Promise<Locator> {
  await page.goto(`/devices/${pc.id}`)
  await settle(page)
  await page.getByRole('button', { name: 'Install agent' }).first().click()
  const dialog = page.getByRole('dialog', { name: `Install the Orbit agent on ${pc.hostname}` })
  await expect(dialog).toBeVisible()
  await openAdvanced(dialog)
  return dialog
}

/** Orbit Setup comes first (Phase 2b); the PowerShell steps are folded under "Advanced". */
async function openAdvanced(dialog: Locator) {
  await expect(dialog.getByRole('heading', { name: 'Use Orbit Setup (recommended)' })).toBeVisible()
  const toggle = dialog.getByRole('button', { name: 'Advanced: install with PowerShell' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
}

async function a11yBothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400)
    await expectA11y(page, `${label} (${theme})`)
  }
}

/** Nothing inside the dialog is wider than the dialog, and it doesn't scroll sideways. */
async function expectDialogFits(dialog: Locator, label: string) {
  const problems = await dialog.evaluate((el) => {
    const out: string[] = []
    const box = el.getBoundingClientRect()
    if (box.right > document.documentElement.clientWidth + 1) out.push(`dialog is wider than the screen: ${box.right}px`)
    for (const c of Array.from(el.querySelectorAll('*'))) {
      const r = c.getBoundingClientRect()
      if (r.width > 0 && r.right > box.right + 1) out.push(`sticks out: <${c.tagName.toLowerCase()}> ${(c.textContent ?? '').trim().slice(0, 50)}`)
      // A long value inside a text box scrolls inside the box, and screen-reader-only text is a clipped 1px box.
      if (c.tagName === 'INPUT' || r.width <= 1) continue
      if (c.scrollWidth > c.clientWidth + 1 && getComputedStyle(c).overflowX !== 'visible') out.push(`scrolls sideways: <${c.tagName.toLowerCase()}>`)
    }
    return [...new Set(out)].slice(0, 10)
  })
  expect(problems, `dialog layout at ${label}`).toEqual([])
}

test.describe('Install agent', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })
  test.afterAll(() => removeZips())

  test('agentless PC without an installer on the server: steps and how to upload one', async ({ page }) => {
    removeZips()
    const watch = watchPage(page)
    const pc = await agentlessPc(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)
    // In the header and in the "No Orbit agent on this PC" card.
    await expect(page.getByRole('button', { name: 'Install agent' })).toHaveCount(2)
    const dialog = await openDialog(page, pc)

    await expect(dialog).toContainText(`(last IP ${pc.primary_ip})`)
    for (const ip of orbitIpsFor(pc.primary_ip)) await expect(dialog.getByText(`Test-NetConnection ${ip} -Port 10051`)).toBeVisible()
    await expect(dialog.getByText(/^Test-NetConnection /)).toHaveCount(orbitIpsFor(pc.primary_ip).length)
    await expect(dialog.getByText('No installer on the Orbit server yet')).toBeVisible()
    await expect(dialog.getByText('.\\infra\\tools\\New-OrbitInstallerZip.ps1 -Upload')).toBeVisible()
    await expect(dialog.getByRole('button', { name: /Download installer/ })).toHaveCount(0)
    await expect(dialog.getByText('& C:\\Orbit-Agent\\agent\\installer\\Install-Orbit.cmd')).toBeVisible()
    await expect(dialog.getByText('Get-Content C:\\ProgramData\\Orbit\\install.log -Tail 1')).toBeVisible()
    await expect(dialog).toContainText('=== Orbit install finished OK ===')
    await expect(dialog).toContainText('it replaces this entry and keeps its RDP history')
    await a11yBothThemes(page, 'install agent dialog, no installer')
    await expectEnglishOnly(page, 'install agent dialog, no installer')

    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    watch.expectClean()
  })

  test('with an installer: download, 1-hour link without sign-in, copy buttons, audit log', async ({ page, context, request }) => {
    putZip()
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    const watch = watchPage(page)
    const pc = await agentlessPc(page)
    const dialog = await openDialog(page, pc)

    const download = dialog.getByRole('button', { name: 'Download installer (0.2.1, 2.5 MB)' })
    await expect(download).toBeVisible()
    const [file] = await Promise.all([page.waitForEvent('download'), download.click()])
    expect(file.suggestedFilename()).toBe(ZIP)
    expect(statSync(await file.path()).size).toBe(ZIP_SIZE)
    await expect(
      dialog.getByText(`Expand-Archive -LiteralPath "$env:USERPROFILE\\Downloads\\${ZIP}" -DestinationPath C:\\Orbit-Agent -Force`),
    ).toBeVisible()

    // 1-hour link: copied, shown in a box, and it downloads without a session.
    await dialog.getByRole('button', { name: 'Copy 1-hour link' }).click()
    const box = dialog.getByLabel('Link for the PC')
    await expect(box).toHaveValue(/\/api\/agent-installer\/download\?token=[\w.-]+$/)
    const url = await box.inputValue()
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(url)
    await expect(dialog).toContainText(/Copied\. It works for 1 hour, until \d\d:\d\d, without signing in\./)
    const anon = await request.get(url) // no dashboard cookie
    expect(anon.status()).toBe(200)
    expect((await anon.body()).length).toBe(ZIP_SIZE)
    const broken = await request.get(url.replace(/.$/, (c) => (c === 'A' ? 'B' : 'A')))
    expect(broken.status()).toBe(403)
    expect((await broken.json()).detail).toContain('not valid')

    // Copy buttons put the exact command on the clipboard.
    const orbitIp = orbitIpsFor(pc.primary_ip)[0]
    const copy = dialog.getByRole('button', { name: copyCheckName(pc.primary_ip, orbitIp), exact: true })
    await copy.click()
    await expect(copy).toHaveText('Copied')
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(`Test-NetConnection ${orbitIp} -Port 10051`)
    await dialog.getByRole('button', { name: 'Copy line 2: run the installer' }).click()
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('& C:\\Orbit-Agent\\agent\\installer\\Install-Orbit.cmd')

    await a11yBothThemes(page, 'install agent dialog with an installer')
    await expectEnglishOnly(page, 'install agent dialog with an installer')
    await page.keyboard.press('Escape')

    // Both actions are in the audit log, in plain English, against this PC.
    await page.goto('/admin/audit')
    await settle(page)
    await expect(page.getByText('Downloaded the agent installer').first()).toBeVisible()
    await expect(page.getByText('Made a 1-hour installer download link').first()).toBeVisible()
    watch.expectClean()
  })

  test('Pending: install on any PC, and the room an RDP-connected PC had is pre-selected', async ({ page }) => {
    const watch = watchPage(page)
    const tree = (await (await page.request.get('/api/tree')).json()) as { name: string; rooms: { id: number; name: string }[] }[]
    const rooms = tree.flatMap((b) => b.rooms.map((r) => ({ ...r, branch: b.name })))
    const room = rooms[1] ?? rooms[0]
    const pending = (await (await page.request.get('/api/devices/pending')).json()).items as {
      id: number
      hostname: string
      type: string
      discovered_by: string
    }[]
    const target = pending.find((d) => d.type !== 'unknown' && d.discovered_by === 'agent')
    expect(target, 'a pending agent device in the demo data').toBeTruthy()
    const note = `Was in ${room.branch} → ${room.name} as an RDP-connected PC`
    // Pretend this agent PC replaced an RDP-connected PC record that was placed in `room` (the backend tests
    // cover how the suggestion is made).
    await page.route('**/api/devices/pending', async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      for (const d of body.items) if (d.id === target!.id) Object.assign(d, { suggested_room_id: room.id, placement_note: note })
      await route.fulfill({ response: res, json: body })
    })
    await page.goto('/pending')
    await settle(page)

    await page.getByRole('button', { name: 'Install agent on a PC' }).click()
    const dialog = page.getByRole('dialog', { name: 'Install the Orbit agent on a PC' })
    await expect(dialog.getByRole('link', { name: 'Make an install code' })).toHaveAttribute('href', '/admin/install-codes')
    await openAdvanced(dialog)
    // Any PC: Orbit doesn't know its network, so both addresses are tested.
    await expect(dialog).toContainText("Orbit doesn't know this PC's network, so test both Orbit addresses.")
    await expect(dialog).toContainText('Approve it into a room.')
    await expect(dialog.getByText('Test-NetConnection 192.168.5.67 -Port 10051')).toBeVisible()
    await expect(dialog.getByText('Test-NetConnection 192.168.72.67 -Port 10051')).toBeVisible()
    await a11yBothThemes(page, 'install agent dialog from Pending')
    await dialog.getByRole('button', { name: 'Close', exact: true }).last().click()
    await expect(dialog).toHaveCount(0)

    await expect(page.getByText(note)).toBeVisible()
    await page.getByLabel(`Select ${target!.hostname}`).check()
    const select = page.getByRole('combobox', { name: 'Room' })
    await expect(select).toHaveValue(String(room.id))
    await expect(page.getByText('Suggested: its room as an RDP-connected PC')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Approve to room' })).toBeEnabled()
    // A room the admin picks wins over the suggestion.
    const other = rooms.find((r) => r.id !== room.id)!
    await select.selectOption(String(other.id))
    await expect(select).toHaveValue(String(other.id))
    await expect(page.getByText('Suggested: its room as an RDP-connected PC')).toHaveCount(0)
    watch.expectClean()
  })

  test('staff without "Install Orbit on PCs" see no Install agent button', async ({ page }) => {
    await page.route('**/api/auth/me', async (route) => {
      const res = await route.fetch()
      const me = await res.json()
      await route.fulfill({ response: res, json: { ...me, role: 'staff', permissions: ['devices.view', 'rdp.view'] } })
    })
    const pc = await agentlessPc(page)
    await page.goto(`/devices/${pc.id}`)
    await settle(page)
    await expect(page.getByText('No Orbit agent on this PC').first()).toBeVisible()
    await expect(page.getByRole('button', { name: /Install agent/ })).toHaveCount(0)
    await page.goto('/pending')
    await settle(page)
    await expect(page.getByRole('button', { name: /Install agent/ })).toHaveCount(0)
  })

  test('a retired RDP-connected PC record names the device that replaced it, with no Edit or Retire', async ({ page }) => {
    const watch = watchPage(page)
    const pc = await agentlessPc(page)
    const all = (await (await page.request.get('/api/devices?limit=500')).json()).items as (Pc & { discovered_by: string })[]
    const agentPc = all.find((d) => d.discovered_by === 'agent' && d.id !== pc.id)!
    // The backend tests cover the merge; here the page gets a merged record (state retired, replaced_by set).
    await page.route(`**/api/devices/${pc.id}`, async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      const replaced_by = { id: agentPc.id, hostname: agentPc.hostname, discovered_by: 'agent' }
      await route.fulfill({ response: res, json: { ...body, state: 'retired', retired_at: '2026-09-27T10:15:00Z', replaced_by } })
    })
    await page.goto(`/devices/${pc.id}`)
    await settle(page)
    await expect(page.getByText(/^Retired on .+\. Replaced by/)).toBeVisible()
    await expect(page.getByText('(agent installed)', { exact: false })).toBeVisible()
    for (const name of ['Edit', 'Retire', 'Install agent'])
      await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
    await a11yBothThemes(page, 'retired device page')
    await expectEnglishOnly(page, 'retired device page')
    await page.getByRole('link', { name: agentPc.hostname, exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/devices/${agentPc.id}$`))
    watch.expectClean()
  })

  test('375 px: the device page and the dialog fit without sideways scrolling', async ({ page }) => {
    putZip()
    await page.setViewportSize({ width: 375, height: 800 })
    const pc = await agentlessPc(page)
    const dialog = await openDialog(page, pc)
    await expect(dialog.getByRole('button', { name: /Download installer/ })).toBeVisible()
    await dialog.getByRole('button', { name: 'Copy 1-hour link' }).click()
    await expect(dialog.getByLabel('Link for the PC')).toBeVisible()
    await expectDialogFits(dialog, '375 px')
    await page.keyboard.press('Escape')
    await expectNoOverflow(page, 'agentless device page at 375 px')
  })
})
