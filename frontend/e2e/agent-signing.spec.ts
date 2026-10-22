// Admin → Agent updates → Upload release (requests 138 + 145) with a fake Orbit Signer played by this test: the dialog pairs
// the Orbit PC (the one-time code and command, "confirm it's you" first), continues by itself when the signer's heartbeat
// makes it ready, sends the signing password encrypted in the browser (this test decrypts it with the signer's private
// key: WebCrypto in the browser and here must agree), shows the steps live, the signer uploads a signed bundle and the
// dialog says uploaded; then unpair. axe in light and dark, 375 px, English only.
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { request as pwRequest } from '@playwright/test'
import { readFileSync, rmSync } from 'node:fs'
import { webcrypto } from 'node:crypto'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { ADMIN, apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, screenshot, settle, watchPage } from './helpers'

const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const E2E_DIR = join(tmpdir(), 'orbit-e2e')
const BUNDLE = join(E2E_DIR, `release-files-${API_PORT}`, 'Orbit-Release-0.0.6.zip')
const UPLOADED = join(E2E_DIR, `agent-releases-${API_PORT}`, 'installers')
const PASSPHRASE = 'correct horse – battery staple ü'

async function bothThemes(page: Page, label: string) {
  await page.mouse.move(0, 0)
  for (const theme of ['light', 'dark'] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
    await page.waitForTimeout(300)
    await expectA11y(page, `${label} (${theme})`)
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

/** The Orbit Signer's side: its own key pair and token, no dashboard cookies. */
class FakeSigner {
  token = ''
  constructor(
    private readonly api: APIRequestContext,
    private readonly keys: CryptoKeyPair,
  ) {}

  static async create(): Promise<{ signer: FakeSigner; n: string; e: string }> {
    const keys = (await webcrypto.subtle.generateKey(
      { name: 'RSA-OAEP', modulusLength: 3072, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' },
      true,
      ['encrypt', 'decrypt'],
    )) as CryptoKeyPair
    const jwk = await webcrypto.subtle.exportKey('jwk', keys.publicKey)
    const api = await pwRequest.newContext({ baseURL: `http://127.0.0.1:${API_PORT}` })
    const b64 = (s: string | undefined) => Buffer.from(s as string, 'base64url').toString('base64')
    return { signer: new FakeSigner(api, keys), n: b64(jwk.n), e: b64(jwk.e) }
  }

  private auth() {
    return { Authorization: `Orbit-Signer ${this.token}` }
  }

  async pair(code: string, n: string, e: string) {
    const r = await this.api.post('/api/signer/pair', { data: { code, key_n: n, key_e: e, host_name: 'WIN-OBU4J742GQC', user_name: 'sujeet', signer_version: '1.0.0' } })
    expect(r.status(), await r.text()).toBe(201)
    this.token = (await r.json()).token
  }

  async beat() {
    const r = await this.api.post('/api/signer/heartbeat', {
      headers: this.auth(),
      data: { signer_version: '1.0.0', main_version: '0.0.6', suggested_notes: 'PC Helper 0.0.6: e2e notes', key_has_passphrase: true },
    })
    expect(r.status()).toBe(204)
  }

  async beatStatus(): Promise<number> {
    return (await this.api.post('/api/signer/heartbeat', { headers: this.auth(), data: {} })).status()
  }

  async next(): Promise<{ id: number; version: string; enc_passphrase: string; use_for_new_installs: boolean; publish_setup: boolean } | null> {
    const r = await this.api.post('/api/signer/jobs/next', { headers: this.auth(), data: {} })
    if (r.status() === 204) return null
    expect(r.status()).toBe(200)
    return r.json()
  }

  async decrypt(enc: string): Promise<string> {
    const plain = await webcrypto.subtle.decrypt({ name: 'RSA-OAEP' }, this.keys.privateKey, Buffer.from(enc, 'base64'))
    return new TextDecoder().decode(plain)
  }

  async step(id: number, step: string, state: string, text = '') {
    const r = await this.api.post(`/api/signer/jobs/${id}/progress`, { headers: this.auth(), data: { step, state, text } })
    expect(r.status()).toBe(200)
  }

  async upload(id: number) {
    const r = await this.api.post(`/api/signer/jobs/${id}/release`, {
      headers: { ...this.auth(), 'Content-Type': 'application/octet-stream' },
      data: readFileSync(BUNDLE),
    })
    expect(r.status(), await r.text()).toBe(201)
  }

  async finish(id: number) {
    const r = await this.api.post(`/api/signer/jobs/${id}/finish`, { headers: this.auth(), data: { ok: true } })
    expect(r.status()).toBe(200)
  }

  async dispose() {
    await this.api.dispose()
  }
}

test.describe('agent signing', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await apiLogin(page)
  })

  test.afterAll(() => {
    // Leave no installer behind for the other specs (install-agent.spec.ts expects none, then only its own).
    for (const f of ['Orbit-Agent-Installer-0.0.6.zip', 'Orbit-Agent-Installer-0.0.6.release.json', 'Orbit-Agent-Installer-0.0.6.release.sig'])
      rmSync(join(UPLOADED, f), { force: true })
  })

  test('Upload release: pair inside the dialog, sign with the password, live steps, unpair', async ({ page }) => {
    const watch = watchPage(page)
    const { signer, n, e } = await FakeSigner.create()
    try {
      await page.goto('/admin/agent-updates?tab=signing') // an older link: opens the dialog; there is no Signing tab any more
      // the open dialog is modal, so the page behind it is hidden from the accessibility tree: look with includeHidden
      await expect(page.getByRole('heading', { level: 1, name: 'Agent updates', includeHidden: true })).toHaveCount(1)
      await expect(page.getByRole('tab', { name: 'Signing' })).toHaveCount(0)
      const dlg = page.getByRole('dialog', { name: 'Upload release' })
      await expect(dlg).toBeVisible()
      await expect(dlg.getByText(/Step 1 of 3/)).toBeVisible()
      await expect(dlg.getByText(/not paired yet/)).toBeVisible()
      await settle(page)
      await bothThemes(page, 'upload release step 1')

      // ---- pair: Next shows the one-time pairing; "confirm it's you", then the code and the command
      await dlg.getByRole('button', { name: 'Next' }).click()
      await expect(dlg.getByText('This is needed only once.')).toBeVisible()
      watch.allow(/^\/api\/agent-updates\/signing\/pair-code$/, 403)
      await dlg.getByRole('button', { name: 'Pair the Orbit PC' }).click()
      const confirm = page.getByRole('dialog', { name: "Confirm it's you" })
      await confirm.getByLabel('Your password').fill(ADMIN.password)
      await confirm.getByRole('button', { name: 'Confirm' }).click()
      await expect(confirm).toBeHidden()
      const command = await dlg.getByLabel('Command for the Orbit PC').inputValue()
      expect(command).toMatch(/^\.\\infra\\host\\signer\\Install-OrbitSigner\.ps1 -PairCode [A-Z2-9]{4}(-[A-Z2-9]{4}){3} -Server https:\/\/orbit:\d+$/)
      await expect(dlg.getByText(/Run it once on the Orbit PC, signed in as the operator/)).toBeVisible()
      await bothThemes(page, 'upload release pairing')
      const code = /-PairCode (\S+)/.exec(command)![1]
      await signer.pair(code, n, e)
      await signer.beat()

      // ---- the dialog continues by itself: step 2, the signing password with the eye; options folded away
      const pass = dlg.getByLabel('Signing password')
      await expect(pass).toBeVisible({ timeout: 15_000 })
      await expect(dlg.getByText(/Step 2 of 3/)).toBeVisible()
      await pass.fill(PASSPHRASE)
      await dlg.getByRole('button', { name: 'Show password' }).click()
      await expect(pass).toHaveAttribute('type', 'text')
      await expect(dlg.getByRole('checkbox', { name: /Use for new installs/ })).toHaveCount(0)
      await dlg.getByRole('button', { name: 'More options' }).click()
      await expect(dlg.getByLabel('Notes')).toHaveValue('PC Helper 0.0.6: e2e notes')
      await dlg.getByRole('checkbox', { name: /Use for new installs/ }).click() // keep the other specs' "newest" choice
      await settle(page)
      await bothThemes(page, 'upload release step 2')
      await screenshot(page, 'agent-signing-ready-1440-light')

      // ---- Build and sign (the confirmation still holds): the browser sends only ciphertext
      const posted = page.waitForRequest((r) => r.url().endsWith('/api/agent-updates/signing/jobs') && r.method() === 'POST')
      await dlg.getByRole('button', { name: 'Build and sign' }).click()
      const body = (await posted).postDataJSON() as Record<string, unknown>
      expect(JSON.stringify(body)).not.toContain('battery')
      expect(body).toMatchObject({ version: '0.0.6', use_for_new_installs: false, publish_setup: true })
      await expect(dlg.getByText('Waiting for the signer on the Orbit PC to pick it up…')).toBeVisible()

      const job = await signer.next()
      expect(job).not.toBeNull()
      expect(await signer.decrypt(job!.enc_passphrase)).toBe(PASSPHRASE)
      expect(await signer.next()).toBeNull() // handed out once; the server no longer has the ciphertext

      const steps = dlg.getByRole('list', { name: 'Steps of PC Helper 0.0.6' })
      await signer.step(job!.id, 'prepare', 'running')
      await expect(steps).toContainText('Get the code from main: Running')
      await signer.step(job!.id, 'prepare', 'done', 'origin/main at abc1234, PC Helper 0.0.6')
      await signer.step(job!.id, 'build', 'running')
      await expect(steps).toContainText('origin/main at abc1234, PC Helper 0.0.6')
      await expect(steps).toContainText('Build Orbit Setup: Running')
      await expect(dlg.getByRole('button', { name: 'Stop after this step' })).toBeVisible()
      await bothThemes(page, 'upload release running')
      for (const s of ['build', 'sign']) {
        if (s !== 'build') await signer.step(job!.id, s, 'running')
        await signer.step(job!.id, s, 'done')
      }
      await signer.step(job!.id, 'upload', 'running')
      await signer.upload(job!.id)
      await signer.step(job!.id, 'upload', 'done', 'Release 0.0.6 uploaded and checked.')
      for (const s of ['setup_server', 'setup_site']) {
        await signer.step(job!.id, s, 'running')
        await signer.step(job!.id, s, 'done')
      }
      await signer.finish(job!.id)

      // ---- done: uploaded, then the choice (request 142); the release is in the lists
      await expect(dlg.getByText('PC Helper 0.0.6 is signed and uploaded.')).toBeVisible({ timeout: 15_000 })
      await expect(steps).toContainText('Publish the Orbit Setup download page: Done')
      await expect(dlg.getByRole('button', { name: 'Roll out to all PCs' })).toBeVisible()
      await bothThemes(page, 'upload release done')
      await page.setViewportSize({ width: 375, height: 812 })
      await settle(page)
      await expectNoOverflow(page, 'upload release 375px')
      await page.setViewportSize({ width: 1440, height: 900 })
      await dlg.getByRole('button', { name: 'Upload only' }).click()
      await expect(dlg).toBeHidden()
      await expect(page).not.toHaveURL(/tab=signing/)
      await signer.beat()
      const releases = await page.request.get('/api/agent-updates/releases')
      const r6 = (await releases.json()).releases.find((r: { version: string }) => r.version === '0.0.6')
      expect(r6.installer.signed).toBe(true)
      expect(r6.published_by).toBe('admin')

      // ---- opened again: the version is already uploaded, so step 1 says so
      await page.getByRole('button', { name: 'Upload release', exact: true }).click()
      const again = page.getByRole('dialog', { name: 'Upload release' })
      await expect(again.getByRole('alert')).toContainText('already uploaded', { timeout: 15_000 })
      await expect(again.getByRole('button', { name: 'Next' })).toBeDisabled()

      // ---- the audit log has the job, never the password
      const audit = await page.request.get('/api/audit', { params: { action: 'agent_update.sign_job' } })
      const auditText = await audit.text()
      expect(auditText).toContain('0.0.6')
      expect(auditText).not.toContain('battery')
      expect(auditText).not.toContain(job!.enc_passphrase.slice(0, 40))

      // ---- unpair (inside the dialog)
      await again.getByRole('button', { name: 'Unpair the Orbit PC' }).click()
      await again.getByRole('button', { name: 'Unpair', exact: true }).click()
      await expect(again.getByText(/not paired yet/)).toBeVisible()
      expect(await signer.beatStatus()).toBe(401)

      await expectEnglishOnly(page, 'upload release')
      watch.expectClean()
    } finally {
      await signer.dispose()
    }
  })
})
