// Phase 1 audit backlog (2026-09-29): tables that fit their cards at 1440 px with long real names (also with a
// classic 15 px scrollbar), Top data users rows as links, full agent update notes, the network split on Internet
// usage, "Retired" instead of "Unknown", the "Waiting for approval" banner, one "no client PC" label, no blank
// Build row on a Linux device, and both Orbit addresses in the Install agent dialog when the PC's network is unknown.
// Checks axe in light and dark, overflow at 1440 and 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage, openAllSections } from './helpers'

// 1440 px as Playwright's headless browser draws it (no scrollbars), and 1440 px in a normal browser, where the
// page's scrollbar takes 15 px (the live audit used one; that is where Devices was 9 px too wide).
const WIDTHS = [
  { width: 1440, label: '1440 px' },
  { width: 1425, label: '1440 px with a 15 px scrollbar' },
]

// Real-world long values: Windows names are at most 15 characters; the rest is from the live system or longer.
const LONG = {
  branch: 'Head office',
  room: 'Dealing room 2',
  ip: '192.168.72.100',
  user: 'WIN-OBU4J742GQC\\Administrator',
  os: 'Windows Server 2022 Standard Evaluation',
  serial: '03000200-0400-0500-0006-000700080009',
  note: 'Connects to HO-SR-RDP01 (serves Branch 1) and HO-SR-RDP07 (serves Branch 2): choose a room',
  guess: 'Windows Server, desktop chassis, 3 people logged in over Remote Desktop',
}
const name15 = (h: string, i: number) => `${h.replace(/[^A-Z0-9]/gi, '')}${i}XXXXXXXXXXXXXXX`.slice(0, 15).toUpperCase()
const daysAgoIso = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString()

type Row = Record<string, unknown>

/** Every device row gets the longest realistic values; some become agentless, unknown or retired. */
function longDeviceRow(d: Row, i: number): Row {
  const out: Row = {
    ...d,
    hostname: name15(String(d.hostname), i),
    branch_name: LONG.branch,
    room_name: LONG.room,
    primary_ip: LONG.ip,
    internet: 'lan_only',
    internet_expected: false,
    logged_in_user: LONG.user,
    last_input_at: daysAgoIso(12),
    last_seen_at: daysAgoIso(12),
  }
  if (i % 3 === 0) Object.assign(out, { type: 'rdp_client', discovered_by: 'rdp', online: 'unknown' })
  if (i % 3 === 1) Object.assign(out, { type: 'shared_pc', online: 'offline' })
  return out
}

async function mockLongDevices(page: Page) {
  await page.route(/\/api\/devices\?/, async (route) => {
    const res = await route.fetch()
    const body = (await res.json()) as { items: Row[] }
    await route.fulfill({ response: res, json: { ...body, items: body.items.map(longDeviceRow) } })
  })
}

async function mockLongPending(page: Page) {
  await page.route('**/api/devices/pending', async (route) => {
    const res = await route.fetch()
    const body = (await res.json()) as { items: Row[] }
    const items = body.items.map((d, i) =>
      d.type === 'unknown'
        ? d
        : {
            ...d,
            hostname: name15(String(d.hostname), i),
            primary_ip: LONG.ip,
            serial: LONG.serial,
            os_name: LONG.os,
            logged_in_user: LONG.user,
            placement_note: LONG.note,
            rdp_multi_branch: true,
            type_guess: 'shared_pc',
            type_guess_reason: LONG.guess,
            ...(i % 2 === 0 ? { discovered_by: 'rdp', type: 'rdp_client' } : {}),
          },
    )
    await route.fulfill({ response: res, json: { ...body, items } })
  })
}

/** The named table's scroll box: content width and box width, with the column widths for the message. */
async function tableFit(page: Page, caption: string) {
  const table = page.getByRole('table', { name: caption })
  await expect(table).toBeVisible()
  return table.evaluate((t) => {
    const box = t.parentElement as HTMLElement
    const widths = [...t.querySelectorAll('thead th')]
      .filter((th) => (th as HTMLElement).offsetWidth > 0)
      .map((th) => `${(th.textContent ?? '').trim() || '(select)'}=${Math.round(th.getBoundingClientRect().width)}`)
    return { scroll: box.scrollWidth, client: box.clientWidth, widths: widths.join(', ') }
  })
}

async function expectTableFits(page: Page, caption: string) {
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w.width, height: 900 })
    await page.waitForTimeout(250)
    const fit = await tableFit(page, caption)
    expect(fit.scroll, `"${caption}" at ${w.label}: ${fit.scroll}px in a ${fit.client}px card (${fit.widths})`).toBeLessThanOrEqual(fit.client + 1)
  }
  await page.setViewportSize({ width: 1440, height: 900 })
}

async function checkPage(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} ${theme}`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
  await expectEnglishOnly(page, label)
}

async function onPhone(page: Page, label: string) {
  await page.setViewportSize({ width: 375, height: 800 })
  await page.waitForTimeout(300)
  await expectNoOverflow(page, `${label} at 375 px`)
  await page.setViewportSize({ width: 1440, height: 900 })
}

interface Dev {
  id: number
  hostname: string
  type: string
  discovered_by: string
  primary_ip: string | null
}

async function devices(page: Page, query = 'limit=500'): Promise<Dev[]> {
  return ((await (await page.request.get(`/api/devices?${query}`)).json()) as { items: Dev[] }).items
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const d = (await devices(page, `q=${encodeURIComponent(hostname)}&limit=5`)).find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

/** Changes fields of one device's detail response (GET /api/devices/{id}). */
async function patchDevice(page: Page, id: number, patch: (body: Row) => Row) {
  await page.route(new RegExp(`/api/devices/${id}$`), async (route) => {
    const res = await route.fetch()
    await route.fulfill({ response: res, json: patch((await res.json()) as Row) })
  })
}

/** The <dd> next to a KeyValue label on the device page. */
const valueOf = (page: Page, label: string) => page.locator('dt', { hasText: new RegExp(`^${label}$`) }).locator('xpath=following-sibling::dd[1]')

test.describe('Audit backlog 2026-09-29', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('Devices, Pending and Locations tables fit their cards at 1440 px with long real names', async ({ page }) => {
    const watch = watchPage(page)
    await mockLongDevices(page)
    await mockLongPending(page)

    // Devices, branch tree open: the type is a small line under the hostname.
    await page.goto('/devices')
    await settle(page)
    await expect(page.getByRole('button', { name: /^Hide branches and rooms$/ })).toBeVisible()
    const table = page.getByRole('table', { name: 'Devices' })
    await expect(table.locator('tbody tr').first().locator('td').first()).toContainText(/RDP-connected PC|Shared PC|PC|Server/)
    await expect(table.getByText('LAN only (expected)').first()).toBeVisible()
    // Devices: PC specs and Antivirus are in the default set (request 161), so this table scrolls inside its card;
    // checkPage below proves the page itself never scrolls sideways.
    await checkPage(page, 'devices, long names')
    await screenshot(page, 'backlog-devices-long-1440')

    // Pending: serial under the name, placement in one column, Windows and user together, Last seen in view.
    await page.goto('/pending')
    await settle(page)
    const pending = page.getByRole('table', { name: 'Pending devices' })
    for (const header of ['Hostname', 'Placement', 'Type', 'IP', 'Windows and user', 'Last seen'])
      await expect(pending.getByRole('columnheader', { name: header, exact: true })).toBeVisible()
    await expect(pending.getByText(LONG.serial).first()).toBeVisible()
    await expect(pending.getByText(LONG.serial).first()).toHaveAttribute('title', `Serial: ${LONG.serial}`)
    await expect(pending.getByText(LONG.note).first()).toBeVisible()
    await expectTableFits(page, 'Pending devices')
    await checkPage(page, 'pending, long names')
    await screenshot(page, 'backlog-pending-long-1440')
    await onPhone(page, 'pending, long names')

    // Locations, tree open: the logged-in user is a line under the hostname.
    await page.goto('/admin/locations')
    await settle(page)
    const where = page.getByRole('table', { name: 'Devices in All branches' })
    await expect(where.getByText(LONG.user).first()).toHaveAttribute('title', `User: ${LONG.user}`)
    await expectTableFits(page, 'Devices in All branches')
    await checkPage(page, 'locations, long names')
    await onPhone(page, 'locations, long names')
    watch.expectClean()
  })

  test('the Software tab and Agent updates fit at 1440 px; release notes open in full', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-PC01')
    await patchDevice(page, id, (body) => ({
      ...body,
      software: [
        {
          name: 'Microsoft Visual C++ 2015-2022 Redistributable (x64) - 14.38.33135 with a very long product name',
          version: '14.38.33135.0.2026.09.29-release-candidate',
          publisher: 'Microsoft Corporation, Windows Developer Platform and Tools Division',
          installed_on: '2026-09-01T00:00:00Z',
        },
        { name: 'Mesh Agent', version: '2026-02-16 06:13:44.000+05:30', publisher: '', installed_on: null },
        ...((body.software as Row[]) ?? []),
      ],
    }))
    await page.goto(`/devices/${id}`)
    await settle(page)
    await page.getByRole('tab', { name: /^Software/ }).click()
    const software = page.getByRole('table', { name: 'Installed software' })
    await expect(software.getByText('Microsoft Corporation, Windows Developer', { exact: false })).toHaveAttribute(
      'title',
      'Microsoft Corporation, Windows Developer Platform and Tools Division',
    )
    await expectTableFits(page, 'Installed software')
    await checkPage(page, 'software tab, long names')

    const notes =
      'Line checker for the trading gateways, updater fixes, Windows activation in the inventory, and a much longer note that never fits in the column of the table.'
    await page.route('**/api/agent-updates', async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { versions: Row[] }
      await route.fulfill({ response: res, json: { ...body, versions: body.versions.map((v) => ({ ...v, notes })) } })
    })
    await page.goto('/admin/agent-updates')
    await settle(page)
    await openAllSections(page)
    await expectTableFits(page, 'Published agent versions')
    const versions = page.getByRole('table', { name: 'Published agent versions' })
    const trigger = versions.getByRole('button', { name: notes }).first()
    await expect(trigger).toHaveAttribute('title', notes) // hover
    // Keyboard: Tab reaches it, Enter opens the full text, Esc closes.
    await trigger.focus()
    await page.keyboard.press('Enter')
    const popover = page.getByRole('dialog', { name: /^Notes for / })
    await expect(popover).toContainText(notes)
    await checkPage(page, 'agent update notes open')
    await page.keyboard.press('Escape')
    await expect(popover).toHaveCount(0)
    // Tap / click opens it too.
    await trigger.click()
    await expect(page.getByRole('dialog', { name: /^Notes for / })).toContainText(notes)
    await page.keyboard.press('Escape')
    await checkPage(page, 'agent updates')
    watch.expectClean()
  })

  test('Internet usage: Top data users rows link to the device; the network split keeps names and amounts apart', async ({ page }) => {
    const watch = watchPage(page)
    await page.route(/\/api\/usage\/top\?/, async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { items: Row[] }
      const [first, ...rest] = body.items
      const purposes = [
        { purpose: 'unknown', rx_bytes: 30_000_000_000, tx_bytes: 6_700_000_000 },
        { purpose: 'trading', rx_bytes: 1_000_000_000, tx_bytes: 200_000_000 },
      ]
      await route.fulfill({ response: res, json: { ...body, items: first ? [{ ...first, purposes }, ...rest] : [] } })
    })
    await page.goto('/usage')
    await settle(page)
    const table = page.getByRole('table', { name: 'Top data users by network cards' })
    const row = table.locator('tbody tr').first()
    await expect(row).toBeVisible()
    // Name and amount apart on screen ("Network purpose not set: 36.7 GB") and for screen readers (", " between).
    const split = row.locator('td').last()
    await expect(split).toContainText('Network purpose not set: 36.7 GB')
    await expect(split).toContainText('Trading: 1.2 GB')
    await expect(split.locator('span.font-medium', { hasText: /^36\.7 GB$/ })).toHaveCount(1)
    const spoken = (await split.textContent())?.replace(/\s+/g, ' ') ?? ''
    expect(spoken).not.toContain('set 36.7')
    expect(spoken).toContain(', Trading: 1.2 GB') // a pause between purposes for screen readers

    // A real link (keyboard, open in a new tab); the row is not a second tab stop.
    const link = row.getByRole('link').first()
    const host = (await link.innerText()).trim()
    await expect(link).toHaveAttribute('href', /^\/devices\/\d+\?tab=network$/)
    expect(await row.getAttribute('tabindex')).toBeNull()
    await checkPage(page, 'internet usage')
    await link.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/devices\/\d+\?tab=network$/)
    await expect(page.getByRole('heading', { level: 1, name: host })).toBeVisible()
    // Clicking elsewhere in the row still opens the device.
    await page.goBack()
    await settle(page)
    await page.getByRole('table', { name: 'Top data users by network cards' }).locator('tbody tr').first().locator('td').nth(2).click()
    await expect(page).toHaveURL(/\/devices\/\d+\?tab=network$/)
    watch.expectClean()
  })

  test('a retired device shows "Retired", never "Unknown"', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-PC01')
    await patchDevice(page, id, (body) => ({ ...body, state: 'retired', online: 'unknown', internet: 'unknown', retired_at: '2026-09-28T10:15:00Z' }))
    await page.goto(`/devices/${id}`)
    await settle(page)
    const header = page.getByRole('heading', { level: 1, name: 'HO-R1-PC01' }).locator('..')
    await expect(header.getByText('Retired', { exact: true })).toBeVisible()
    await expect(header.getByText('Unknown', { exact: true })).toHaveCount(0)
    await expect(page.getByText(/^Retired on .+\./).first()).toBeVisible()
    await checkPage(page, 'retired device')

    // A list that shows a retired row says so too.
    await page.route(/\/api\/devices\?/, async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { items: Row[] }
      const items = body.items.map((d) => (d.id === id ? { ...d, state: 'retired', online: 'unknown' } : d))
      await route.fulfill({ response: res, json: { ...body, items } })
    })
    await page.goto('/devices?q=HO-R1-PC01')
    await settle(page)
    const row = page
      .getByRole('table', { name: 'Devices' })
      .locator('tbody tr')
      .filter({ has: page.getByText('HO-R1-PC01', { exact: true }) })
    await expect(row.locator('td').nth(1)).toHaveText('Retired')
    watch.expectClean()
  })

  test('a pending device page says it is waiting for approval', async ({ page }) => {
    const watch = watchPage(page)
    const pending = ((await (await page.request.get('/api/devices/pending')).json()) as { items: Dev[] }).items
    const pc = pending.find((d) => d.type !== 'unknown' && d.discovered_by === 'agent')
    expect(pc, 'a pending agent device in the demo data').toBeTruthy()
    await page.goto(`/devices/${pc!.id}`)
    await settle(page)
    await expect(page.getByText('Waiting for approval.')).toBeVisible()
    await expect(page.getByText(/not in the device lists and totals until you approve it and choose its room/)).toBeVisible()
    await checkPage(page, 'pending device page')
    await onPhone(page, 'pending device page')
    await screenshot(page, 'backlog-pending-device')
    await page.getByRole('link', { name: 'Approve on the Pending page' }).click()
    await expect(page).toHaveURL(/\/pending$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Pending devices' })).toBeVisible()

    // Staff who may not approve see the notice without the button.
    await page.route('**/api/auth/me', async (route) => {
      const res = await route.fetch()
      await route.fulfill({ response: res, json: { ...(await res.json()), role: 'staff', permissions: ['devices.view'] } })
    })
    await page.goto(`/devices/${pc!.id}`)
    await settle(page)
    await expect(page.getByText(/until an administrator approves it and chooses its room/)).toBeVisible()
    await expect(page.getByRole('link', { name: 'Approve on the Pending page' })).toHaveCount(0)
    watch.expectClean()
  })

  test('"At the machine" for a session without a client PC', async ({ page }) => {
    const watch = watchPage(page)
    await page.route(/\/api\/rdp\/sessions/, async (route) => {
      const res = await route.fetch()
      const body = (await res.json()) as { items: Row[] }
      const [first, ...rest] = body.items
      // The oldest sessions, so they sort to the first page.
      const noClient = { client_name: null, client_ip: null, client_device_id: null, client_branch_name: null, client_room_name: null }
      const at = { logon_at: '2026-01-05T04:00:00Z', ended_at: null }
      const consoleSession = { ...first, ...noClient, ...at, id: 999_001, state: 'active' }
      const lost = { ...first, ...noClient, ...at, id: 999_002, state: 'disconnected' }
      await route.fulfill({ response: res, json: { ...body, items: [consoleSession, lost, first, ...rest] } })
    })
    await page.goto('/rdp')
    await settle(page)
    const table = page.getByRole('table', { name: 'RDP sessions' }).first()
    // The demo's shared PC may have its own console session too.
    await expect(table.getByText('At the machine', { exact: true }).first()).toBeVisible()
    await expect(table.getByText('— (disconnected)', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('Console (at the server)')).toHaveCount(0)
    await expect(page.getByText('At this machine')).toHaveCount(0)
    watch.expectClean()
  })

  test('a Linux device has no blank Build row; an empty build says it is not reported', async ({ page }) => {
    const watch = watchPage(page)
    const id = await deviceId(page, 'HO-R1-PC01')
    const linux = { name: 'Ubuntu 24.04.3 LTS', version: '', build: '', install_date: null, last_boot_at: null }
    await patchDevice(page, id, (body) => ({ ...body, hostname: 'orbit-vm', os: linux, os_name: linux.name, windows_activation: null }))
    await page.goto(`/devices/${id}`)
    await settle(page)
    await expect(valueOf(page, 'OS')).toHaveText('Ubuntu 24.04.3 LTS')
    await expect(page.locator('dt', { hasText: /^Build$/ })).toHaveCount(0)
    await expect(page.locator('dt', { hasText: /^Windows activation$/ })).toHaveCount(0)
    await checkPage(page, 'linux device')
    await page.unrouteAll({ behavior: 'wait' })

    // A Windows PC whose agent sent an empty build: the row says why, like every other row.
    await patchDevice(page, id, (body) => ({ ...body, os: { ...(body.os as Row), build: '' } }))
    await page.reload()
    await settle(page)
    await expect(valueOf(page, 'Build')).toHaveText(/^Not reported/)
    watch.expectClean()
  })

  test('Install agent: both Orbit addresses when the PC network is unknown, one on a host LAN', async ({ page }) => {
    const watch = watchPage(page)
    const pc = (await devices(page, 'type=rdp_client&limit=500')).find((d) => d.discovered_by === 'rdp')
    expect(pc, 'an agentless RDP-connected PC in the demo data').toBeTruthy()
    const open = async (ip: string | null) => {
      await page.unrouteAll({ behavior: 'wait' })
      await patchDevice(page, pc!.id, (body) => ({ ...body, primary_ip: ip }))
      await page.goto(`/devices/${pc!.id}`)
      await settle(page)
      await page.getByRole('button', { name: 'Install agent' }).first().click()
      const dialog = page.getByRole('dialog', { name: `Install the Orbit agent on ${pc!.hostname}` })
      await expect(dialog).toBeVisible()
      // Orbit Setup comes first (Phase 2b); the PowerShell steps are under "Advanced".
      await dialog.getByRole('button', { name: 'Advanced: install with PowerShell' }).click()
      return dialog
    }
    const both = ['Test-NetConnection 192.168.5.67 -Port 10051', 'Test-NetConnection 192.168.72.67 -Port 10051']

    let dialog = await open(null)
    await expect(dialog).toContainText("Orbit doesn't know this PC's network, so test both Orbit addresses. The agent uses the one that answers.")
    for (const line of both) await expect(dialog.getByText(line, { exact: true })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Copy the network check command for 192.168.72.67' })).toBeVisible()
    await expect(dialog).toContainText('At least one must show TcpTestSucceeded : True.')
    await checkPage(page, 'install agent, network unknown')

    dialog = await open('10.10.1.150')
    await expect(dialog).toContainText("This IP is not on one of Orbit's two networks, so test both Orbit addresses.")
    for (const line of both) await expect(dialog.getByText(line, { exact: true })).toBeVisible()

    dialog = await open('192.168.72.30')
    await expect(dialog.getByText('Test-NetConnection 192.168.72.67 -Port 10051', { exact: true })).toBeVisible()
    await expect(dialog.getByText('Test-NetConnection 192.168.5.67 -Port 10051', { exact: true })).toHaveCount(0)
    await expect(dialog).toContainText('It must show TcpTestSucceeded : True.')
    watch.expectClean()
  })
})
