// Firewalls page admin (req 10, read-only monitoring settings): add → test connection → edit keeps
// the saved secrets → remove. Checks axe in light and dark, 375 px layout and English-only text.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, SCREENSHOT_DIR, settle, watchPage } from './helpers'

const NAME = 'E2E-FGT-01'
const LINE = 'E2E lease line'

interface Fw {
  id: number
  name: string
  model: string | null
  snmp_saved: boolean
  api_saved: boolean
}
interface LineRow {
  id: number
  name: string
  firewall_id: number | null
  firewall_port: string | null
}

async function findFirewall(page: Page): Promise<Fw | undefined> {
  const res = await page.request.get('/api/firewalls')
  return ((await res.json()) as { items: Fw[] }).items.find((f) => f.name === NAME)
}

async function findLine(page: Page): Promise<LineRow> {
  const res = await page.request.get('/api/lines')
  return ((await res.json()) as { items: LineRow[] }).items.find((l) => l.name === LINE)!
}

async function themeCheck(page: Page, label: string) {
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test.describe('firewall admin', () => {
  test.beforeEach(async ({ page }) => {
    // The theme is switched in place (a reload would close the dialogs); without motion the colours
    // change at once, so axe never measures a half-finished transition.
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test('add, test, edit (secrets kept) and remove a firewall', async ({ page }) => {
    const watch = watchPage(page)
    // A line of our own to link, so the demo lines stay as they are for other tests.
    const created = await page.request.post('/api/lines', { data: { name: LINE, kind: 'leased', isp: 'E2E ISP' } })
    expect(created.status()).toBe(201)

    await page.goto('/firewalls')
    await settle(page)

    // ---- add ----
    await page.getByRole('button', { name: 'Add firewall' }).click()
    const add = page.getByRole('dialog', { name: 'Add firewall' })
    await expect(add).toBeVisible()
    await add.getByLabel('Name', { exact: true }).fill(NAME)
    await add.getByLabel('Management IP').fill('127.0.0.1')
    await add.getByRole('button', { name: 'Add firewall' }).click()
    await expect(add.getByText("Use the firewall's LAN or WAN address")).toBeVisible()
    await add.getByLabel('Management IP').fill('192.168.77.1')
    await add.getByLabel('Model').fill('40F')
    await add.getByLabel('Branch', { exact: true }).selectOption({ index: 1 })

    // SNMP: a partly filled user is caught before it reaches the server.
    await add.getByLabel('SNMPv3 username').fill('orbit')
    await add.getByRole('button', { name: 'Add firewall' }).click()
    await expect(add.getByText('Enter the auth password')).toBeVisible()
    await expect(add.getByLabel('Auth password')).toHaveAttribute('type', 'password')
    await add.getByLabel('Auth password').fill('auth-secret-1')
    await add.getByLabel('Privacy password').fill('priv-secret-1')
    await expect(add.getByLabel('Privacy protocol')).toHaveValue('aes256')

    // FortiGate: token only, no username; the certificate help explains where to find it.
    await expect(add.getByLabel('API username')).toHaveCount(0)
    await add.getByLabel('API token').fill('fgt-token-123')
    await expect(add.getByText(/open https:\/\/192\.168\.77\.1 from a LAN PC/)).toBeVisible()
    await add.getByLabel('Certificate SHA-256 (optional)').fill('zz')
    await add.getByRole('button', { name: 'Add firewall' }).click()
    await expect(add.getByText('A SHA-256 fingerprint has 64 hex characters (colons are fine)')).toBeVisible()
    await add.getByLabel('Certificate SHA-256 (optional)').fill(Array(32).fill('AB').join(':'))

    // WAN port mapping.
    await add.getByLabel('Link a line').selectOption({ label: LINE })
    await add.getByRole('button', { name: 'Link', exact: true }).click()
    await add.getByLabel(`${LINE} port`).fill('wan 1')
    await add.getByRole('button', { name: 'Add firewall' }).click()
    await expect(add.getByText('Use the interface name without spaces, e.g. wan1 or Port2')).toBeVisible()
    await add.getByLabel(`${LINE} port`).fill('wan1')

    await themeCheck(page, 'add firewall dialog')
    await expectEnglishOnly(page, 'add firewall dialog')
    await add.getByRole('button', { name: 'Add firewall' }).click()
    await expect(add).toHaveCount(0)

    const fw = await findFirewall(page)
    expect(fw).toMatchObject({ model: '40F', snmp_saved: true, api_saved: true })
    expect(JSON.stringify(fw)).not.toContain('fgt-token-123')
    expect(await findLine(page)).toMatchObject({ firewall_id: fw!.id, firewall_port: 'wan1' })

    // ---- test connection (demo provider) ----
    await settle(page)
    await page.getByRole('button', { name: `Test connection to ${NAME}` }).click()
    const result = page.getByRole('status', { name: `Connection test of ${NAME}` })
    await expect(result.getByText('SNMP OK')).toBeVisible()
    await expect(result.getByText('API OK')).toBeVisible()
    await expect(result.getByText('Demo mode: no real connection was made.')).toBeVisible()
    await themeCheck(page, 'firewalls with test result')
    await screenshot(page, 'firewall-admin-1440-light')

    // ---- edit: secrets are never shown and stay saved when left empty ----
    await page.getByRole('button', { name: `Edit ${NAME}` }).click()
    const edit = page.getByRole('dialog', { name: `Edit ${NAME}` })
    await expect(edit).toBeVisible()
    await expect(edit.getByLabel('API token')).toHaveValue('')
    await expect(edit.getByLabel('Auth password')).toHaveValue('')
    await expect(edit.getByLabel('Privacy password')).toHaveValue('')
    await expect(edit.getByText('Saved. Leave empty to keep it.').first()).toBeVisible()
    await expect(edit.getByLabel('Auth protocol')).toHaveValue('')
    await expect(edit.getByLabel('Brand')).toBeDisabled()
    await expect(edit.getByLabel(`${LINE} port`)).toHaveValue('wan1')
    const html = await edit.innerHTML()
    for (const secret of ['fgt-token-123', 'auth-secret-1', 'priv-secret-1']) expect(html).not.toContain(secret)

    // Changing the IP warns that saved credentials go away; changing it back removes the warning.
    await edit.getByLabel('Management IP').fill('192.168.77.2')
    await expect(edit.getByRole('alert')).toContainText('Saved SNMP settings and the API login are deleted')
    await edit.getByLabel('Management IP').fill('192.168.77.1')
    await expect(edit.getByRole('alert')).toHaveCount(0)

    await edit.getByLabel('Model').fill('40F rev B')
    await edit.getByLabel(`${LINE} port`).fill('wan2')
    await themeCheck(page, 'edit firewall dialog')
    await edit.screenshot({ path: `${SCREENSHOT_DIR}/firewall-edit-dialog-light.png`, animations: 'disabled' })

    await page.setViewportSize({ width: 375, height: 812 })
    await expectA11y(page, 'edit firewall dialog 375px')
    await expectNoOverflow(page, 'edit firewall dialog 375px')
    await page.setViewportSize({ width: 1440, height: 900 })

    await edit.getByRole('button', { name: 'Save changes' }).click()
    await expect(edit).toHaveCount(0)
    expect(await findFirewall(page)).toMatchObject({ model: '40F rev B', snmp_saved: true, api_saved: true })
    expect(await findLine(page)).toMatchObject({ firewall_id: fw!.id, firewall_port: 'wan2' })
    // Only the model went to the server: no secrets, so the saved ones were kept.
    const audit = await page.request.get('/api/audit', { params: { action: 'firewall.update' } })
    const last = ((await audit.json()) as { items: { target_id: number; detail: Record<string, unknown> }[] }).items[0]
    expect(last).toMatchObject({ target_id: fw!.id, detail: { model: '40F rev B' } })

    // ---- 375 px page ----
    await page.setViewportSize({ width: 375, height: 812 })
    await settle(page)
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
      await expectA11y(page, `firewalls page 375px (${theme})`)
      await expectNoOverflow(page, `firewalls page 375px ${theme}`)
    }
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    await page.setViewportSize({ width: 1440, height: 900 })

    // ---- remove ----
    await page.getByRole('button', { name: `Remove ${NAME}` }).click()
    const confirm = page.getByRole('dialog', { name: `Remove ${NAME}?` })
    await expect(confirm).toContainText('Nothing is changed on the firewall itself.')
    await themeCheck(page, 'remove firewall dialog')
    await confirm.getByRole('button', { name: 'Remove firewall' }).click()
    await expect(confirm).toHaveCount(0)
    await expect(page.getByRole('button', { name: `Edit ${NAME}` })).toHaveCount(0)
    expect(await findFirewall(page)).toBeUndefined()
    expect(await findLine(page)).toMatchObject({ firewall_id: null })

    await page.request.delete(`/api/lines/${(await findLine(page)).id}`)
    watch.expectClean()
  })
})
