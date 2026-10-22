import { describe, expect, it } from 'vitest'
import type { SigningStatus, SignerInfo } from './signing'
import { buildBlocker, explainError, explainJobFailure, signerReady, stageAfterChoice, stageWhilePairing, stepCounter } from './upload-release'

const signer = (over: Partial<SignerInfo> = {}): SignerInfo => ({
  id: 1,
  key_id: 'k',
  key_n: 'AQAB',
  key_e: 'AQAB',
  host_name: 'H',
  user_name: 'u',
  paired_at: '2026-10-22T08:00:00Z',
  paired_by: 'a',
  last_seen_at: null,
  online: true,
  signer_version: '1',
  main_version: '0.7.2',
  main_version_released: false,
  suggested_notes: '',
  key_has_passphrase: true,
  problem: null,
  ...over,
})
const status = (over: Partial<SigningStatus> = {}): SigningStatus => ({
  as_of: '2026-10-22T09:00:00Z',
  paired: true,
  signer: signer(),
  job: null,
  locked_until: null,
  pair_code_expires_at: null,
  server_url: 'https://orbit:8443',
  ...over,
})

describe('steps', () => {
  it('goes to the password, the pairing or the upload', () => {
    expect(stageAfterChoice('build', status())).toBe('password')
    expect(stageAfterChoice('build', status({ signer: signer({ online: false }) }))).toBe('pair')
    expect(stageAfterChoice('build', status({ paired: false, signer: null }))).toBe('pair')
    expect(stageAfterChoice('build', undefined)).toBe('pair')
    expect(stageAfterChoice('file', undefined)).toBe('working')
  })
  it('continues by itself from the pairing step when the signer is online', () => {
    expect(stageWhilePairing('pair', status())).toBe('password')
    expect(stageWhilePairing('pair', status({ paired: false, signer: null }))).toBe('pair')
    expect(stageWhilePairing('what', status())).toBe('what')
    expect(signerReady(status({ signer: signer({ online: false }) }))).toBe(false)
  })
  it('counts the steps of each path', () => {
    expect(stepCounter('build', 'what')).toBe('Step 1 of 3')
    expect(stepCounter('build', 'password')).toBe('Step 2 of 3')
    expect(stepCounter('build', 'working')).toBe('Step 3 of 3')
    expect(stepCounter('file', 'working')).toBe('Step 2 of 2')
  })
  it('blocks step 1 for a version that is already uploaded or a locked signer', () => {
    expect(buildBlocker(status())).toBeNull()
    expect(buildBlocker(status({ paired: false, signer: null }))).toBeNull()
    expect(buildBlocker(status({ signer: signer({ main_version_released: true }) }))).toMatch('already uploaded')
    expect(buildBlocker(status({ locked_until: '2026-10-22T10:00:00Z' }))).toMatch('locked')
    expect(buildBlocker(undefined)).toMatch('Checking')
  })
})

describe('explainError', () => {
  it('maps the signing codes to plain words and the step to return to', () => {
    expect(explainError({ code: 'wrong_passphrase' })).toEqual({ message: 'The signing password is wrong. Type it again.', back: 'password' })
    expect(explainError({ code: 'too_many_wrong_passphrases', status: 429 }).message).toMatch('5 wrong signing passwords')
    expect(explainError({ code: 'signer_offline' }).message).toMatch('Sign in to the Orbit PC as the operator')
    expect(explainError({ code: 'not_paired' }).message).toMatch('not paired')
    expect(explainError({ code: 'already_released' }).message).toMatch('already uploaded')
    expect(explainError({ code: 'version_exists' }).message).toMatch('already uploaded')
    expect(explainError({ code: 'job_running' }).message).toMatch('already running')
    expect(explainError({ code: 'signer_changed' }).message).toMatch('paired again')
    expect(explainError({ code: 'version_changed' }).message).toMatch('changed')
    expect(explainError({ code: 'office_only' }).message).toMatch('office network')
  })
  it('maps the upload codes', () => {
    for (const code of ['bad_signature', 'bad_package', 'bad_release', 'bad_installer', 'not_a_release', 'installer_mismatch', 'unsafe_path'])
      expect(explainError({ code }).message).toMatch('not a signed Orbit release')
    expect(explainError({ code: 'too_large', status: 413 }).message).toMatch('too large')
    expect(explainError({ status: 413 }).message).toMatch('too large')
    expect(explainError({ code: 'not_enough_space' }).message).toMatch('disk space')
    expect(explainError({ code: 'upload_failed', status: 0 }).message).toMatch('connection')
    expect(explainError({ code: 'no_trusted_key' }).message).toMatch('trusted signing key')
  })
  it('maps the confirmation, rate limit and sign-in problems', () => {
    expect(explainError({ code: 'step_up_cancelled' }).message).toMatch("Confirm it's you")
    expect(explainError({ code: 'step_up_required' }).message).toMatch('ran out')
    expect(explainError({ code: 'too_many_requests', status: 429 }).message).toMatch('Too many')
    expect(explainError({ status: 403 }).message).toMatch('super admin')
  })
  it("shows the server's own words for an unknown error", () => {
    expect(explainError({ code: 'something_new', status: 500, message: 'Disk exploded' }).message).toBe('Disk exploded')
    expect(explainError({ status: 500 }).message).toMatch('Something went wrong')
  })
})

describe('explainJobFailure', () => {
  it('uses the signer code, else its text', () => {
    expect(explainJobFailure({ state: 'failed', error_code: 'wrong_passphrase', error: 'Wrong passphrase' }).back).toBe('password')
    expect(explainJobFailure({ state: 'failed', error_code: null, error: 'Build Orbit Setup: csc.exe failed' }).message).toBe('Build Orbit Setup: csc.exe failed')
    expect(explainJobFailure({ state: 'cancelled', error_code: null, error: null }).message).toMatch('Stopped')
    expect(explainJobFailure({ state: 'expired', error_code: null, error: null }).message).toMatch('did not pick the job up')
  })
})

