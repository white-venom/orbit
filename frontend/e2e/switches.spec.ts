// Managed switch ports (req 20): the Ports tab of a switch, "Connected to … port …" on a PC,
// and the SNMP section of Add device. Checks axe in light and dark, overflow at 1440 and 375 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, setTheme, settle, watchPage } from './helpers'

interface PortRow {
  index: number
  name: string
  admin_up: boolean
  oper_up: boolean
  errors_in: number | null
  uplink: boolean
  connected_device: { id: number; hostname: string } | null
}
interface Detail {
  id: number
  hostname: string
  switch: { ports: PortRow[] } | null
  connected_switch_port: { switch_id: number; switch_name: string; port_name: string } | null
}

async function detail(page: Page, id: number): Promise<Detail> {
  const res = await page.request.get(`/api/devices/${id}`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Detail
}

/** The demo switch with live port data (a demo switch can be "offline" for an hour now and then). */
async function liveSwitch(page: Page): Promise<Detail> {
  const res = await page.request.get('/api/devices?type=switch&limit=50')
  const items = ((await res.json()) as { items: { id: number; hostname: string }[] }).items
  items.sort((a, b) => (a.hostname === 'HO-SR-SW02' ? -1 : b.hostname === 'HO-SR-SW02' ? 1 : 0))
  for (const s of items) {
    const d = await detail(page, s.id)
    if (d.switch && d.switch.ports.some((p) => p.oper_up && p.connected_device)) return d
  }
  throw new Error('no demo switch with live ports')
}

test.describe('managed switches', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('switch Ports tab: port map and table, both themes, 1440 and 375 px', async ({ page }) => {
    const watch = watchPage(page)
    const sw = await liveSwitch(page)
    const ports = sw.switch!.ports
    await page.goto(`/devices/${sw.id}`)
    await expect(page.getByRole('heading', { level: 1, name: sw.hostname })).toBeVisible()
    await page.getByRole('tab', { name: /^Ports/ }).click()
    await settle(page)

    const map = page.getByRole('list', { name: `Port map of ${sw.hostname}` })
    await expect(map).toBeVisible()
    await expect(map.getByRole('listitem')).toHaveCount(ports.length)
    // Status is always a text label, never colour alone.
    await expect(map.getByText(/^Up (100M|1G)$/).first()).toBeVisible()
    if (ports.some((p) => p.admin_up && !p.oper_up)) await expect(map.getByText('Down', { exact: true }).first()).toBeVisible()
    if (ports.some((p) => !p.admin_up)) await expect(map.getByText('Disabled', { exact: true }).first()).toBeVisible()
    if (ports.some((p) => p.uplink)) await expect(map.getByText('Uplink', { exact: true }).first()).toBeVisible()
    if (ports.some((p) => (p.errors_in ?? 0) > 0)) await expect(page.getByText(/\d+ with errors/)).toBeVisible()

    const table = page.getByRole('table', { name: 'Switch ports' })
    await expect(table).toBeVisible()
    const linked = ports.find((p) => p.oper_up && p.connected_device)!
    const link = table.getByRole('link', { name: linked.connected_device!.hostname })
    await expect(link).toBeVisible()

    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await page.getByRole('tab', { name: /^Ports/ }).click()
      await settle(page)
      await expectA11y(page, `switch ports (${theme}, 1440px)`)
      await expectNoOverflow(page, `switch ports ${theme} 1440px`)
      await screenshot(page, `switch-ports-1440-${theme}`)
    }
    await expectEnglishOnly(page, 'switch ports')

    await page.setViewportSize({ width: 375, height: 812 })
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await page.getByRole('tab', { name: /^Ports/ }).click()
      await settle(page)
      await expectA11y(page, `switch ports (${theme}, 375px)`)
      await expectNoOverflow(page, `switch ports ${theme} 375px`)
      if (theme === 'light') await screenshot(page, 'switch-ports-375-light')
    }

    // The connected PC link opens that PC.
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('table', { name: 'Switch ports' }).getByRole('link', { name: linked.connected_device!.hostname }).click()
    await expect(page.getByRole('heading', { level: 1, name: linked.connected_device!.hostname })).toBeVisible()
    watch.expectClean()
  })

  test('a PC shows which switch port it is connected to', async ({ page }) => {
    const watch = watchPage(page)
    const sw = await liveSwitch(page)
    const port = sw.switch!.ports.find((p) => p.oper_up && p.connected_device)!
    const pc = await detail(page, port.connected_device!.id)
    expect(pc.connected_switch_port).toEqual({ switch_id: sw.id, switch_name: sw.hostname, port_name: port.name })

    await page.goto(`/devices/${pc.id}`)
    await expect(page.getByRole('heading', { level: 1, name: pc.hostname })).toBeVisible()
    await settle(page)
    const row = page.getByText(`Connected to ${sw.hostname} port ${port.name}`)
    await expect(row).toBeVisible()
    for (const theme of ['light', 'dark'] as const) {
      await setTheme(page, theme)
      await settle(page)
      await expectA11y(page, `pc switch port (${theme})`)
    }
    await page.getByRole('link', { name: sw.hostname, exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: sw.hostname })).toBeVisible()
    watch.expectClean()
  })

  test('Add device shows SNMP settings for a switch', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices')
    await settle(page)
    await page.getByRole('button', { name: 'Add device' }).click()
    const dialog = page.getByRole('dialog', { name: 'Add device' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('Type').selectOption('switch')
    await expect(dialog.getByRole('group', { name: 'SNMP for port monitoring' })).toBeVisible()
    await expect(dialog.getByLabel('Community')).toHaveAttribute('type', 'password')
    await dialog.getByLabel('SNMP version').selectOption('3')
    await expect(dialog.getByLabel('Auth protocol')).toBeVisible()
    await expect(dialog.getByLabel('Privacy password')).toHaveAttribute('type', 'password')
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await expectA11y(page, `add switch dialog (${theme})`)
    }
    await expectEnglishOnly(page, 'add switch dialog')
    await dialog.getByLabel('Type').selectOption('printer')
    await expect(dialog.getByRole('group', { name: 'SNMP for port monitoring' })).toHaveCount(0)
    watch.expectClean()
  })
})
