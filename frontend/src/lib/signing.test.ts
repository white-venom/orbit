// @vitest-environment node
// The passphrase encryption (WebCrypto RSA-OAEP SHA-256, decrypted on the Orbit PC by .NET RSACng; the PowerShell
// side is checked by infra/host/tests/Test-OrbitSigner.ps1) and which state the Signing tab shows.
import { describe, expect, it } from 'vitest'
import { encryptPassphrase, jobFailure, signBlocker, signingView, visibleSteps, type SigningStatus, type SignJob, type SignerInfo } from './signing'

const fromB64url = (s: string) => Buffer.from(s, 'base64url').toString('base64')

async function keyPair() {
  const pair = (await crypto.subtle.generateKey(
    { name: 'RSA-OAEP', modulusLength: 3072, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' },
    true,
    ['encrypt', 'decrypt'],
  )) as CryptoKeyPair
  const jwk = await crypto.subtle.exportKey('jwk', pair.publicKey)
  return { pair, n: fromB64url(jwk.n as string), e: fromB64url(jwk.e as string) }
}

const signer = (over: Partial<SignerInfo> = {}): SignerInfo => ({
  id: 1,
  key_id: '0123456789abcdef',
  key_n: 'AQAB',
  key_e: 'AQAB',
  host_name: 'WIN-OBU4J742GQC',
  user_name: 'sujeet',
  paired_at: '2026-10-22T08:00:00Z',
  paired_by: 'admin',
  last_seen_at: '2026-10-22T09:00:00Z',
  online: true,
  signer_version: '1.0.0',
  main_version: '0.7.2',
  main_version_released: false,
  suggested_notes: 'PC Helper 0.7.2: USB drivers off',
  key_has_passphrase: true,
  problem: null,
  ...over,
})

const job = (over: Partial<SignJob> = {}): SignJob => ({
  id: 5,
  version: '0.7.2',
  notes: '',
  use_for_new_installs: true,
  publish_setup: false,
  state: 'running',
  steps: [
    { step: 'prepare', state: 'done', text: '' },
    { step: 'build', state: 'running', text: '' },
    { step: 'sign', state: 'waiting', text: '' },
    { step: 'upload', state: 'waiting', text: '' },
    { step: 'setup_server', state: 'skipped', text: '' },
    { step: 'setup_site', state: 'skipped', text: '' },
  ],
  error_code: null,
  error: null,
  cancel_requested: false,
  created_at: '2026-10-22T09:00:00Z',
  created_by: 'admin',
  picked_at: null,
  updated_at: '2026-10-22T09:00:00Z',
  finished_at: null,
  result: null,
  ...over,
})

const status = (over: Partial<SigningStatus> = {}): SigningStatus => ({
  as_of: '2026-10-22T09:01:00Z',
  paired: true,
  signer: signer(),
  job: null,
  locked_until: null,
  pair_code_expires_at: null,
  server_url: 'https://192.168.5.67:8443',
  ...over,
})

describe('encryptPassphrase', () => {
  it('RSA-OAEP SHA-256 over UTF-8: the private key gets the passphrase back', async () => {
    const { pair, n, e } = await keyPair()
    const pass = 'Orbit pass ü 1 – strong'
    const ct = await encryptPassphrase(pass, n, e)
    expect(Buffer.from(ct, 'base64')).toHaveLength(384)
    const plain = await crypto.subtle.decrypt({ name: 'RSA-OAEP' }, pair.privateKey, Buffer.from(ct, 'base64'))
    expect(new TextDecoder().decode(plain)).toBe(pass)
    // Random padding: the same passphrase never gives the same ciphertext.
    expect(await encryptPassphrase(pass, n, e)).not.toBe(ct)
    // An empty passphrase (a key without one) still encrypts.
    const empty = await encryptPassphrase('', n, e)
    expect((await crypto.subtle.decrypt({ name: 'RSA-OAEP' }, pair.privateKey, Buffer.from(empty, 'base64'))).byteLength).toBe(0)
  })

  it('says plainly when the page is not secure (no WebCrypto)', async () => {
    await expect(encryptPassphrase('x', 'AQAB', 'AQAB', null)).rejects.toThrow('secure page')
  })
})

describe('signingView', () => {
  const now = Date.parse('2026-10-22T09:01:00Z')
  it('not paired, offline, ready', () => {
    expect(signingView(undefined, null, now)).toBe('loading')
    expect(signingView(status({ paired: false, signer: null }), null, now)).toBe('not_paired')
    expect(signingView(status({ signer: signer({ online: false }) }), null, now)).toBe('offline')
    expect(signingView(status(), null, now)).toBe('ready')
  })
  it('a running job wins; a finished one shows until dismissed or 30 minutes old', () => {
    expect(signingView(status({ job: job({ state: 'waiting' }) }), 5, now)).toBe('running')
    expect(signingView(status({ job: job({ state: 'done', finished_at: '2026-10-22T09:00:00Z' }) }), null, now)).toBe('done')
    expect(signingView(status({ job: job({ state: 'done', finished_at: '2026-10-22T09:00:00Z' }) }), 5, now)).toBe('ready')
    expect(signingView(status({ job: job({ state: 'expired', finished_at: '2026-10-22T09:00:00Z' }) }), null, now)).toBe('failed')
    expect(signingView(status({ job: job({ state: 'failed', finished_at: '2026-10-22T08:00:00Z' }) }), null, now)).toBe('ready')
    expect(signingView(status({ paired: false, signer: null, job: job({ state: 'failed', finished_at: '2026-10-22T08:59:00Z' }) }), 5, now)).toBe('not_paired')
  })
})

describe('signBlocker and job texts', () => {
  const now = Date.parse('2026-10-22T09:01:00Z')
  it('explains why Sign and publish is off', () => {
    expect(signBlocker(status(), 'pass', now)).toBeNull()
    expect(signBlocker(status(), '', now)).toBe('Type the passphrase of the signing key.')
    expect(signBlocker(status({ signer: signer({ key_has_passphrase: false }) }), '', now)).toBeNull()
    expect(signBlocker(status({ signer: signer({ main_version_released: true }) }), 'pass', now)).toMatch('already on the Orbit server')
    expect(signBlocker(status({ signer: signer({ main_version: null }) }), 'pass', now)).toMatch("main's version")
    expect(signBlocker(status({ locked_until: '2026-10-22T10:00:00Z' }), 'pass', now)).toMatch('locked')
    expect(signBlocker(status({ locked_until: '2026-10-22T09:00:00Z' }), 'pass', now)).toBeNull()
  })
  it('skipped steps are hidden; failures read plainly', () => {
    expect(visibleSteps(job()).map((s) => s.step)).toEqual(['prepare', 'build', 'sign', 'upload'])
    expect(jobFailure(job({ state: 'failed', error_code: 'wrong_passphrase', error: 'Wrong passphrase' }))).toBe('Wrong passphrase.')
    expect(jobFailure(job({ state: 'cancelled' }))).toBe('Cancelled.')
    expect(jobFailure(job({ state: 'failed', error: 'Build Orbit Setup: csc.exe failed' }))).toBe('Build Orbit Setup: csc.exe failed')
  })
})
