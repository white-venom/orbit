// Shared PC device type (Pending type guess, devices list, detail) and network purpose (trading LAN:
// "LAN only" is expected there). Checks axe in light and dark, overflow at 1440 px, English only.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

interface Dev {
  id: number
  hostname: string
  type: string
  state: string
  internet: string
  internet_expected: boolean
}
interface Net {
  id: number
  cidr: string
  purpose: string
}

function rows(page: Page, caption: string) {
  return page.getByRole('table', { name: caption }).locator('tbody tr')
}

async function device(page: Page, hostname: string): Promise<Dev> {
  const res = await page.request.get(`/api/devices?q=${encodeURIComponent(hostname)}&limit=50`)
  expect(res.ok()).toBeTruthy()
  const d = ((await res.json()) as { items: Dev[] }).items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!
}

async function network(page: Page, cidr: string): Promise<Net> {
  const items = ((await (await page.request.get('/api/networks')).json()) as { items: Net[] }).items
  return items.find((n) => n.cidr === cidr)!
}

async function a11yBothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0) // no hover styles in the scan
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(400) // colours fade over 120 ms; scan the final ones
    await expectA11y(page, `${label} (${theme})`)
    await expectNoOverflow(page, `${label} ${theme}`)
  }
}

test.describe('Shared PC and network purpose', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })

  test('pending: the type guess is shown and pre-selected, and the chosen type is saved on approval', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/pending')
    await settle(page)
    const host = 'WIN-7Q2HD5L8KMN'
    const row = rows(page, 'Pending devices').filter({ hasText: host })
    await expect(row).toHaveCount(1)
    await expect(row).toContainText('Guess: Shared PC · Desktop chassis with Windows Server, 3 users seen')
    const select = page.getByRole('combobox', { name: `Type for ${host}` })
    await expect(select).toHaveValue('shared_pc')
    // Changing the type does not tick the row (the select sits inside a clickable row).
    await select.selectOption('server')
    await expect(page.getByLabel(`Select ${host}`)).not.toBeChecked()
    await select.selectOption('shared_pc')

    await a11yBothThemes(page, 'pending with type guess')
    await expectEnglishOnly(page, 'pending with type guess')
    await screenshot(page, 'shared-pc-pending')

    await page.getByLabel(`Select ${host}`).check()
    const room = page.getByRole('combobox', { name: 'Room' })
    const value = await room.locator('option', { hasText: /Head Office → Accounts/ }).getAttribute('value')
    await room.selectOption(value!)
    const approved = page.waitForRequest((r) => r.url().endsWith('/api/devices/approve-bulk') && r.method() === 'POST')
    await page.getByRole('button', { name: 'Approve to room' }).click()
    const body = (await approved).postDataJSON() as { types: Record<string, string> }
    expect(Object.values(body.types)).toEqual(['shared_pc'])
    await expect(page.getByRole('status').filter({ hasText: '1 device approved' })).toBeVisible()
    await expect(row).toHaveCount(0)
    expect((await device(page, host)).type).toBe('shared_pc')
    watch.expectClean()
  })

  test('devices: shared PCs filter, detail with users, chassis and Open RDP', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/devices?type=shared_pc')
    await settle(page)
    await expect(page.getByRole('combobox', { name: 'Type' })).toHaveValue('shared_pc')
    await expect(rows(page, 'Devices').filter({ hasText: 'HO-R1-SPC01' })).toHaveCount(1)
    await expect(page.getByRole('img', { name: 'Shared PC' }).first()).toBeVisible()

    const spc = await device(page, 'HO-R1-SPC01')
    await page.goto(`/devices/${spc.id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-R1-SPC01' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('Shared PC · Head Office').first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Open RDP' })).toBeVisible()
    await expect(page.getByText('Desktop / tower')).toBeVisible()
    await a11yBothThemes(page, 'shared pc detail')

    await page.goto(`/devices/${spc.id}?tab=users`)
    await settle(page)
    await expect(page.getByRole('tabpanel').getByText('pankaj.ho').first()).toBeVisible()
    await expect(page.getByRole('tabpanel').getByText('HO-R3-PC02').first()).toBeVisible()
    await a11yBothThemes(page, 'shared pc users tab')
    await expectEnglishOnly(page, 'shared pc users tab')
    watch.expectClean()
  })

  test('trading LAN: LAN only is neutral and not counted as a warning', async ({ page }) => {
    const watch = watchPage(page)
    const trd = await device(page, 'HO-R1-TRD01')
    expect(trd.internet).toBe('lan_only')
    expect(trd.internet_expected).toBe(false)

    await page.goto('/devices?q=HO-R1-TRD01')
    await settle(page)
    await expect(rows(page, 'Devices').first()).toContainText('LAN only (expected)')
    await page.goto('/devices?internet=lan_only')
    await settle(page)
    await expect(rows(page, 'Devices').filter({ hasText: 'HO-R1-TRD01' })).toHaveCount(0)
    await page.goto('/devices?internet=lan_only_expected')
    await settle(page)
    await expect(page.getByRole('combobox', { name: 'Internet' })).toHaveValue('lan_only_expected')
    await expect(rows(page, 'Devices').filter({ hasText: 'HO-R1-TRD01' })).toHaveCount(1)

    await page.goto(`/devices/${trd.id}`)
    await expect(page.getByRole('heading', { level: 1, name: 'HO-R1-TRD01' })).toBeVisible()
    await settle(page)
    await expect(page.getByText('LAN only (expected)').first()).toBeVisible()
    await a11yBothThemes(page, 'trading pc detail')

    await page.goto('/')
    await settle(page)
    const part = page.getByRole('link', { name: /LAN only \(expected\)/ })
    await expect(part).toBeVisible()
    await part.click()
    await expect(page).toHaveURL(/internet=lan_only_expected/)
    watch.expectClean()
  })

  test('networks: purpose column, usage summary, filter and edit', async ({ page }) => {
    const watch = watchPage(page)
    await page.goto('/networks')
    await settle(page)
    await expect(page.getByRole('heading', { name: 'Where networks are used' })).toBeVisible()
    const usage = page.getByRole('list', { name: 'Devices per network purpose' })
    await expect(usage.getByRole('button', { name: /Trading LAN/ })).toBeVisible()
    await expect(page.getByRole('combobox', { name: 'Purpose of 192.168.72.0/24' })).toHaveValue('trading')
    await expect(page.getByRole('combobox', { name: 'Purpose of 192.168.5.0/24' })).toHaveValue('office')
    // A network seen by agents has no purpose yet: a hint says so.
    const unset = rows(page, 'Networks').filter({ hasText: '10.10.3.0/24' })
    await expect(unset).toContainText('Set the purpose')
    await a11yBothThemes(page, 'networks')
    await expectEnglishOnly(page, 'networks')
    await screenshot(page, 'networks-purpose')

    // Filter by purpose (select and usage tile).
    await page.getByRole('combobox', { name: 'Purpose', exact: true }).selectOption('trading')
    await expect(rows(page, 'Networks')).toHaveCount(1)
    await expect(page).toHaveURL(/purpose=trading/)
    await usage.getByRole('button', { name: /Trading LAN/ }).click()
    await expect(page).not.toHaveURL(/purpose=/)

    // Edit: set the purpose; the row stays (the select must not open the device list).
    await page.getByRole('combobox', { name: 'Purpose of 10.10.3.0/24' }).selectOption('branch')
    await expect(page.getByRole('status').filter({ hasText: '10.10.3.0/24 is now: Branch LAN' })).toBeVisible()
    await expect(page).toHaveURL(/\/networks/)
    await expect(unset).not.toContainText('Set the purpose')
    expect((await network(page, '10.10.3.0/24')).purpose).toBe('branch')

    // Reset for the other specs.
    const n = await network(page, '10.10.3.0/24')
    expect((await page.request.patch(`/api/networks/${n.id}`, { data: { purpose: 'unknown' } })).ok()).toBeTruthy()
    watch.expectClean()
  })
})
