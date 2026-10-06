// Linux devices (the Linux Orbit agent): the device page shows a Linux badge, the Linux security rows and only the
// controls that work there (no Screenshot, no Open RDP); the "Install agent" dialog has a Linux tab with the tarball
// download, the 1-hour link and the sudo lines; bash scripts list only Linux devices. The demo data has no Linux
// device, so the device page and the picker use a demo server's answer with Linux data in it (page.route).
// axe light + dark, 375 px, English only, no overflow.
import { expect, test, type Page, type Route } from '@playwright/test'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { gzipSync } from 'node:zlib'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const INSTALLER_DIR = join(tmpdir(), 'orbit-e2e', `agent-installer-${API_PORT}`)
const TARBALL = 'Orbit-Agent-Linux-0.3.0.tar.gz'

// A public test certificate (the dialog only checks its shape; nothing is downloaded with it).
const TEST_CA = ['-----BEGIN CERTIFICATE-----', 'MIIB'.padEnd(64, 'A'), 'QUJD'.padEnd(40, 'B') + '==', '-----END CERTIFICATE-----'].join('\n')

/** A minimal tar.gz (ustar headers, regular files only), enough for the backend's tarfile reader. */
function tarGz(files: { name: string; data: Buffer }[]): Buffer {
  const parts: Buffer[] = []
  for (const f of files) {
    const h = Buffer.alloc(512, 0)
    h.write(f.name, 0, 100, 'utf8')
    h.write('0000644\0', 100)
    h.write('0000000\0', 108)
    h.write('0000000\0', 116)
    h.write(`${f.data.length.toString(8).padStart(11, '0')}\0`, 124)
    h.write(`${Math.floor(Date.now() / 1000).toString(8).padStart(11, '0')}\0`, 136)
    h.fill(' ', 148, 156)
    h.write('0', 156)
    h.write('ustar\0', 257)
    h.write('00', 263)
    let sum = 0
    for (const b of h) sum += b
    h.write(`${sum.toString(8).padStart(6, '0')}\0 `, 148)
    parts.push(h, f.data, Buffer.alloc((512 - (f.data.length % 512)) % 512))
  }
  parts.push(Buffer.alloc(1024))
  return gzipSync(Buffer.concat(parts))
}

/** withCa: the tarball carries bin/orbit-root-ca.crt, so the dialog offers the 1-hour link pinned to it (C11). */
function putTarball(withCa = false) {
  mkdirSync(INSTALLER_DIR, { recursive: true })
  const top = TARBALL.replace(/\.tar\.gz$/, '')
  const files = [{ name: `${top}/install-orbit-linux.sh`, data: Buffer.from('#!/bin/bash\necho test\n') }]
  if (withCa) files.push({ name: `${top}/bin/orbit-root-ca.crt`, data: Buffer.from(`${TEST_CA}\n`) })
  writeFileSync(join(INSTALLER_DIR, TARBALL), tarGz(files))
}
function removeTarball() {
  rmSync(join(INSTALLER_DIR, TARBALL), { force: true })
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

interface Dev {
  id: number
  hostname: string
  type: string
  state: string
  discovered_by?: string
  primary_ip: string | null
}

async function demoDevices(page: Page): Promise<Dev[]> {
  const res = await page.request.get('/api/devices', { params: { limit: 500 } })
  return (await res.json()).items as Dev[]
}

/** The device page of a demo server, answered as a Linux server (Ubuntu, the Linux agent's security data). */
async function asLinux(page: Page, id: number) {
  await page.route(new RegExp(`/api/devices/${id}$`), async (route: Route) => {
    const res = await route.fetch()
    const d = await res.json()
    d.os_family = 'linux'
    d.os_name = 'Ubuntu 24.04.1 LTS'
    d.os = { ...d.os, name: 'Ubuntu 24.04.1 LTS', version: '24.04', build: '', family: 'linux', kernel: '6.8.0-45-generic', desktop: null }
    d.windows_activation = null
    d.antivirus = null
    d.remote = { ...d.remote, rdp_address: null }
    d.security = {
      antivirus: null,
      windows_update: null,
      linux_updates: { pending_count: 14, security_count: 3, reboot_required: true, last_upgrade_at: '2026-09-01T00:00:00Z', manager: 'apt' },
      linux_firewall: { enabled: false, tool: 'ufw' },
      luks: { root: 'on', volumes: [{ device: '/dev/nvme0n1p3', mount: '/', encrypted: true }] },
      local_admins: [
        { name: 'admin', kind: 'user', source: 'local' },
        { name: 'ops', kind: 'user', source: 'local' },
        { name: 'dev1', kind: 'user', source: 'local' },
      ],
    }
    d.security_issues = [
      {
        kind: 'updates_pending',
        severity: 'critical',
        title: '3 security updates pending',
        detail: '3 security updates (14 package updates in all) waiting to install.',
        port: null,
      },
      { kind: 'firewall_off', severity: 'warning', title: 'Firewall off (ufw)', detail: 'The firewall (ufw) is not active.', port: null },
    ]
    await route.fulfill({ response: res, json: d })
  })
}

test.describe('Linux devices', () => {
  test.beforeEach(async ({ page }) => {
    await apiLogin(page)
  })
  test.afterAll(() => removeTarball())

  test('device page: Linux badge, Linux rows, only the controls that work on Linux', async ({ page }) => {
    const watch = watchPage(page)
    const server = (await demoDevices(page)).find((d) => d.type === 'server' && d.state === 'approved' && (d.discovered_by ?? 'agent') === 'agent')
    expect(server, 'a demo agent server').toBeTruthy()
    await asLinux(page, server!.id)
    await page.goto(`/devices/${server!.id}`)
    await settle(page)

    await expect(page.getByRole('heading', { level: 1 })).toContainText(server!.hostname)
    await expect(page.getByText('Linux', { exact: true }).first()).toBeVisible()
    await expect(page.getByText(/Screenshots, messages, Windows updates and software installs are for Windows PCs/)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Screenshot' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Open RDP' })).toHaveCount(0)

    // The card (components/ui/card.tsx: a rounded, bordered div) around the "Software & security" heading.
    const card = page.locator('div.rounded-lg.border').filter({ has: page.getByRole('heading', { name: 'Software & security' }) }).last()
    await expect(card.getByText('Ubuntu 24.04.1 LTS', { exact: true })).toBeVisible()
    await expect(card.getByText('6.8.0-45-generic')).toBeVisible()
    await expect(card.getByText('3 security updates pending')).toBeVisible()
    await expect(card.getByText(/14 package updates in all/)).toBeVisible()
    await expect(card.getByText('Off (ufw)')).toBeVisible()
    await expect(card.getByText('Encrypted (LUKS)')).toBeVisible()
    await expect(card.getByText('sudo / wheel members (3)')).toBeVisible()
    await expect(card.getByText(/Automatic agent updates are for Windows PCs/)).toBeVisible()
    for (const windowsOnly of ['Antivirus', 'Windows Update', 'Windows activation', 'Windows Firewall', 'Screen lock']) {
      await expect(card.getByText(windowsOnly, { exact: true })).toHaveCount(0)
    }
    await expect(page.getByText('3 security updates pending').first()).toBeVisible()

    await bothThemes(page, 'Linux device page')
    await expectEnglishOnly(page, 'Linux device page')
    await page.setViewportSize({ width: 375, height: 800 })
    await settle(page)
    await expectNoOverflow(page, 'Linux device page at 375 px')
    watch.expectClean()
  })

  test('install agent: the Linux tab with the tarball, the 1-hour link and the sudo lines', async ({ page }) => {
    const watch = watchPage(page)
    const pc = (await demoDevices(page)).find((d) => d.discovered_by === 'rdp' && d.primary_ip)
    expect(pc, 'an agentless PC in the demo data').toBeTruthy()

    // No tarball yet: how the operator uploads one.
    removeTarball()
    await page.goto(`/devices/${pc!.id}`)
    await settle(page)
    await page.getByRole('button', { name: 'Install agent' }).first().click()
    const dialog = page.getByRole('dialog', { name: `Install the Orbit agent on ${pc!.hostname}` })
    await expect(dialog.getByRole('tab', { name: 'Windows' })).toHaveAttribute('aria-selected', 'true')
    await dialog.getByRole('tab', { name: 'Linux' }).click()
    await expect(dialog.getByText('No Linux installer on the Orbit server yet')).toBeVisible()
    await expect(dialog.getByText('.\\infra\\tools\\New-OrbitLinuxInstaller.ps1 -Upload')).toBeVisible()
    await expect(dialog.getByText('sudo bash install-orbit-linux.sh')).toBeVisible()
    await page.keyboard.press('Escape')

    // A tarball without the Orbit root CA: no 1-hour link (never curl -k, security review C11); the file is copied by
    // hand and one && chain checks the SHA-256 before anything runs.
    putTarball(false)
    await page.reload()
    await settle(page)
    await page.getByRole('button', { name: 'Install agent' }).first().click()
    await dialog.getByRole('tab', { name: 'Linux' }).click()
    await expect(dialog.getByText(/timeout 3 bash -c '<\/dev\/tcp\/192\.168\.\d+\.67\/10051' && echo "Orbit reachable"/).first()).toBeVisible()
    await expect(dialog.getByRole('button', { name: /Download Linux installer \(0\.3\.0/ })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Copy 1-hour link' })).toHaveCount(0)
    await expect(dialog.getByText(/This installer has no Orbit certificate to check a download with/)).toBeVisible()
    await expect(
      dialog.getByText(
        new RegExp(`^echo '[0-9a-f]{64}  ${TARBALL.replace(/\./g, '\\.')}' \\| sha256sum -c - && tar -xzf '${TARBALL.replace(/\./g, '\\.')}' && cd 'Orbit-Agent-Linux-0\\.3\\.0' && sudo bash install-orbit-linux\\.sh$`),
      ),
    ).toBeVisible()
    await expect(dialog.getByText(/curl/)).toHaveCount(0)
    await page.keyboard.press('Escape')

    // With the CA in the tarball: the 1-hour link and one block that pins the CA, checks, then installs.
    putTarball(true)
    await page.reload()
    await settle(page)
    await page.getByRole('button', { name: 'Install agent' }).first().click()
    await dialog.getByRole('tab', { name: 'Linux' }).click()
    await dialog.getByRole('button', { name: 'Copy 1-hour link' }).click()
    await expect(dialog.getByText(/it works for 1 hour/)).toBeVisible()
    const block = dialog.getByText(/--cacert orbit-root-ca\.crt/)
    await expect(block).toBeVisible()
    const text = (await block.textContent()) ?? ''
    expect(text).toContain('set -euo pipefail')
    expect(text).toContain("cat > orbit-root-ca.crt <<'ORBIT_CA'")
    expect(text).not.toMatch(/curl[^\n]* -k |--insecure/)
    expect(text.indexOf('sha256sum -c -')).toBeLessThan(text.indexOf('sudo bash install-orbit-linux.sh'))

    // The link serves the tarball without a session.
    const curlLine = text.split('\n').find((l) => l.includes('curl ')) ?? ''
    const url = /'([^']*)'$/.exec(curlLine.trim())![1]
    const anon = await page.context().browser()!.newContext()
    const got = await anon.request.get(url)
    expect(got.status()).toBe(200)
    expect(got.headers()['content-type']).toBe('application/gzip')
    await anon.close()

    await bothThemes(page, 'install agent dialog, Linux tab')
    await expectEnglishOnly(page, 'install agent dialog, Linux tab')
    await page.setViewportSize({ width: 375, height: 800 })
    await expectNoOverflow(page, 'install agent dialog at 375 px')
    watch.expectClean()
  })

  test('scripts: a bash script lists only Linux devices', async ({ page }) => {
    const watch = watchPage(page)
    const name = `Disk use on Linux ${Date.now()}`
    const created = await page.request.post('/api/scripts', { data: { name, shell: 'bash', body: 'df -h /\n', timeout_seconds: 60 } })
    expect(created.status()).toBe(201)
    // One demo server answered as Linux in the picker's list.
    let linuxName = ''
    await page.route(/\/api\/control\/devices\?right=scripts\.run/, async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      body.items = body.items.map((d: { type: string; hostname: string; linked: boolean; os_family?: string }) => {
        const linux = d.type === 'server' && d.linked && (!linuxName || linuxName === d.hostname)
        if (linux) linuxName = d.hostname
        return { ...d, os_family: linux ? 'linux' : 'windows' }
      })
      await route.fulfill({ response: res, json: body })
    })
    await page.goto('/control/scripts')
    await settle(page)
    const library = page.getByRole('table', { name: 'Script library' })
    await expect(library.getByRole('row', { name: new RegExp(name) })).toContainText('bash (Linux)')
    await expect(library.getByRole('row', { name: new RegExp(name) })).toContainText('root')
    await library.getByRole('button', { name: `Run ${name} on devices` }).click()
    const dlg = page.getByRole('dialog', { name: `Run ${name}` })
    await expect(dlg.getByText('A bash script runs on Linux devices, so only those are listed.')).toBeVisible()
    const boxes = dlg.getByRole('group', { name: 'Devices' }).getByRole('checkbox')
    await expect(boxes).toHaveCount(1)
    await expect(dlg.getByText(linuxName, { exact: true })).toBeVisible()
    await expect(dlg.getByText(/· Linux ·/)).toBeVisible()
    await expect(dlg.getByText('Runs as root', { exact: false }).first()).toBeVisible()
    await bothThemes(page, 'bash script run dialog')
    await expectEnglishOnly(page, 'bash script run dialog')
    watch.expectClean()
  })
})
