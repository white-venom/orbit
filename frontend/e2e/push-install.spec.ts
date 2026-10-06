// "Install Orbit by IP" (Phase 2b): an Orbit relay PC installs the agent on other PCs by their IP, without touching
// them. Opens from the Install-agent dialog and from Pending -> Unknown devices. The Windows admin password is typed
// each time, shown/hidden by the eye, and never stored. Demo mode: the push becomes a job on the relay.
import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, settle, watchPage } from './helpers'

const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const INSTALLER_DIR = join(tmpdir(), 'orbit-e2e', `agent-installer-${API_PORT}`)
const ZIP = 'Orbit-Agent-Installer-0.2.1.zip'

function putZip() {
  mkdirSync(INSTALLER_DIR, { recursive: true })
  writeFileSync(join(INSTALLER_DIR, ZIP), Buffer.alloc(200_000, 7))
}

/** A grant so the push does not stop for "Confirm it's you". */
async function grantStepUp(page: Page) {
  expect((await page.request.post('/api/auth/step-up', { data: { password: ADMIN.password } })).status()).toBe(200)
}

interface RelayRow {
  id: number
  hostname: string
  primary_ip: string | null
  online: boolean
}

/** An online relay (approved Windows agent PC with a remote-control link), once the demo MeshCentral lists it. */
async function onlineRelay(page: Page): Promise<{ id: number; hostname: string; primary_ip: string }> {
  let relay: RelayRow | undefined
  await expect
    .poll(
      async () => {
        const body = await (await page.request.get('/api/agent-push/relays')).json()
        relay = (body.items as RelayRow[]).find((r) => r.online && !!r.primary_ip)
        return !!relay
      },
      { timeout: 70_000, message: 'the demo MeshCentral lists an online relay PC' },
    )
    .toBe(true)
  return { id: relay!.id, hostname: relay!.hostname, primary_ip: relay!.primary_ip! }
}

function sameSubnet(ip: string, ...last: number[]): string[] {
  const net = ip.slice(0, ip.lastIndexOf('.'))
  return last.map((n) => `${net}.${n}`)
}

test.describe('Install Orbit by IP', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
    await grantStepUp(page)
    putZip()
  })
  test.afterAll(() => rmSync(INSTALLER_DIR, { recursive: true, force: true }))

  test('from the Install-agent dialog: fill PCs, the password eye, pick the relay, start the job', async ({ page }) => {
    const watch = watchPage(page)
    const relay = await onlineRelay(page)
    const targets = sameSubnet(relay.primary_ip, 201, 202)

    await page.goto('/pending')
    await settle(page)
    await page.getByRole('button', { name: 'Install agent on a PC' }).click()
    const outer = page.getByRole('dialog', { name: 'Install the Orbit agent on a PC' })
    await expect(outer).toBeVisible()
    await outer.getByRole('button', { name: 'Install on PCs by IP…' }).click()

    const dialog = page.getByRole('dialog', { name: 'Install Orbit on PCs by IP' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('PCs to install on').fill(targets.join('\n'))
    await dialog.getByLabel('Windows admin username').fill('Administrator')

    // The password eye shows and hides what was typed.
    const pw = dialog.getByLabel('Password', { exact: true })
    await pw.fill('S3cret-Push-Pw')
    await expect(pw).toHaveAttribute('type', 'password')
    await dialog.getByRole('button', { name: 'Show password' }).click()
    await expect(pw).toHaveAttribute('type', 'text')
    await dialog.getByRole('button', { name: 'Hide password' }).click()
    await expect(pw).toHaveAttribute('type', 'password')

    // The relay list loaded and the suggested online relay is picked.
    const relaySelect = dialog.getByLabel('Relay PC')
    await expect.poll(async () => relaySelect.inputValue()).toBe(String(relay.id))

    await expectA11y(page, 'push install dialog')
    await expectEnglishOnly(page, 'push install dialog')

    await dialog.getByRole('button', { name: 'Install Orbit' }).click()
    // The push becomes a job on the relay; Orbit opens the job page.
    await expect(page).toHaveURL(/\/control\/jobs\/\d+$/)
    await expect(page.getByText('Install Orbit by IP').first()).toBeVisible()
    // The password never appears on the job page (only the username and "password not stored").
    await settle(page)
    await expect(page.getByText('S3cret-Push-Pw')).toHaveCount(0)
    await expect(page.getByText('password not stored')).toBeVisible()
    watch.expectClean()
  })

  test('from Pending > Unknown devices: a scan-found Windows PC opens the dialog prefilled', async ({ page }) => {
    const relay = await onlineRelay(page)
    const scanIp = sameSubnet(relay.primary_ip, 231)[0]
    // Inject a scan-found Windows device into Pending (the backend tests cover the real scan).
    await page.route('**/api/devices/pending', async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      body.items.push({
        id: 999001,
        hostname: scanIp,
        serial: `SCAN-${scanIp}`,
        type: 'unknown',
        state: 'pending',
        discovered_by: 'scan',
        guessed_kind: 'windows',
        primary_ip: scanIp,
        ips: [],
        last_seen_at: new Date().toISOString(),
        requested_at: new Date().toISOString(),
      })
      await route.fulfill({ response: res, json: body })
    })
    await page.goto('/pending')
    await settle(page)
    await page.getByRole('button', { name: `Install Orbit on ${scanIp}` }).click()
    const dialog = page.getByRole('dialog', { name: 'Install Orbit on PCs by IP' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('PCs to install on')).toHaveValue(scanIp)
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
  })

  test('bad targets are flagged before anything is sent', async ({ page }) => {
    await page.goto('/pending')
    await settle(page)
    await page.getByRole('button', { name: 'Install agent on a PC' }).click()
    await page.getByRole('dialog', { name: 'Install the Orbit agent on a PC' }).getByRole('button', { name: 'Install on PCs by IP…' }).click()
    const dialog = page.getByRole('dialog', { name: 'Install Orbit on PCs by IP' })
    await dialog.getByLabel('PCs to install on').fill('not a host!!')
    await dialog.getByLabel('Windows admin username').fill('Administrator')
    await dialog.getByLabel('Password', { exact: true }).fill('x')
    await dialog.getByRole('button', { name: 'Install Orbit' }).click()
    await expect(dialog.getByText(/Not a valid IP or hostname/)).toBeVisible()
    await expect(page).not.toHaveURL(/\/control\/jobs\//)
  })
})
