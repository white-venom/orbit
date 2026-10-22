// Admin → Agent updates → Signing (super admins, request 138): sign and publish a PC Helper release from the
// dashboard. The Orbit Signer on the Orbit PC does the work; the passphrase is encrypted here in the browser with the
// signer's public key (RSA-OAEP, SHA-256), so the Orbit server only ever stores ciphertext it can't read, and deletes
// it when the signer picks the job up. Types mirror docs/api-contract.md "Signing".
import { apiGet, apiPost } from './api'

export const SIGNING_QUERY_KEY = ['agent-signing']

export type SignStepName = 'prepare' | 'build' | 'sign' | 'upload' | 'setup_server' | 'setup_site'
export type SignStepState = 'waiting' | 'running' | 'done' | 'failed' | 'skipped'
export type SignJobState = 'waiting' | 'running' | 'done' | 'failed' | 'expired' | 'cancelled'

export interface SignerInfo {
  id: number
  key_id: string
  /** The signer's RSA public key (base64 modulus and exponent). */
  key_n: string
  key_e: string
  host_name: string
  user_name: string
  paired_at: string
  paired_by: string
  last_seen_at: string | null
  online: boolean
  signer_version: string
  /** agent/VERSION on origin/main, as the signer last saw it. */
  main_version: string | null
  /** That version is already on the Orbit server (versions never change). */
  main_version_released: boolean | null
  suggested_notes: string
  /** Whether the update signing key has a passphrase (null: the signer could not tell). */
  key_has_passphrase: boolean | null
  /** A plain problem the signer sees (git fetch failed...). */
  problem: string | null
}

export interface SignStep {
  step: SignStepName
  state: SignStepState
  text: string
}

export interface SignJob {
  id: number
  version: string
  notes: string
  use_for_new_installs: boolean
  publish_setup: boolean
  state: SignJobState
  steps: SignStep[]
  error_code: string | null
  error: string | null
  cancel_requested: boolean
  created_at: string
  created_by: string
  picked_at: string | null
  updated_at: string
  finished_at: string | null
  result: { version: string; result: string; key_id: string; installer_sha256: string; used_for_new_installs: boolean } | null
}

export interface SigningStatus {
  as_of: string
  paired: boolean
  signer: SignerInfo | null
  /** The running job, else the newest one. */
  job: SignJob | null
  /** After 5 wrong passphrases within an hour: no new job before this. */
  locked_until: string | null
  pair_code_expires_at: string | null
  server_url: string
}

export interface PairCode {
  code: string
  expires_at: string
  command: string
}

export interface SignJobInput {
  version: string
  notes: string
  use_for_new_installs: boolean
  publish_setup: boolean
  enc_passphrase: string
  key_id: string
}

export const signingStatus = () => apiGet<SigningStatus>('/agent-updates/signing')
export const makePairCode = () => apiPost<PairCode>('/agent-updates/signing/pair-code')
export const unpairSigner = () => apiPost<SigningStatus>('/agent-updates/signing/unpair')
export const createSignJob = (body: SignJobInput) => apiPost<SignJob>('/agent-updates/signing/jobs', body)
export const cancelSignJob = (id: number) => apiPost<SignJob>(`/agent-updates/signing/jobs/${id}/cancel`)

export const STEP_LABELS: Record<SignStepName, string> = {
  prepare: 'Get the code from main',
  build: 'Build Orbit Setup',
  sign: 'Sign the release',
  upload: 'Upload and check the release',
  setup_server: 'Put Orbit Setup on the Orbit server',
  setup_site: 'Publish the Orbit Setup download page',
}

/** What the tab shows. */
export type SigningView = 'loading' | 'not_paired' | 'offline' | 'ready' | 'running' | 'done' | 'failed'

/** How long a finished job stays on the tab when nobody clicks "Done" / "Try again". */
export const FINISHED_SHOWN_MS = 30 * 60_000

/** A finished job is shown until the super admin clicks "Done" / "Try again" (or for 30 minutes). */
export function signingView(s: SigningStatus | undefined, dismissedJobId: number | null, now: number = Date.now()): SigningView {
  if (!s) return 'loading'
  const job = s.job
  if (job && (job.state === 'waiting' || job.state === 'running')) return 'running'
  const recent = !!job && (!job.finished_at || now - Date.parse(job.finished_at) < FINISHED_SHOWN_MS)
  if (job && recent && job.id !== dismissedJobId) {
    if (job.state === 'done') return 'done'
    if (job.state === 'failed' || job.state === 'expired' || job.state === 'cancelled') return 'failed'
  }
  if (!s.paired || !s.signer) return 'not_paired'
  if (!s.signer.online) return 'offline'
  return 'ready'
}

/** Why "Sign and publish" can't be used now (null: it can). */
export function signBlocker(s: SigningStatus, passphrase: string, now: number = Date.now()): string | null {
  const signer = s.signer
  if (!signer) return 'Pair the signer first.'
  if (!signer.main_version) return "The signer has not read main's version yet."
  if (signer.main_version_released) return `PC Helper ${signer.main_version} is already on the Orbit server. Raise agent\\VERSION on main first.`
  if (s.locked_until && Date.parse(s.locked_until) > now) return 'Signing is locked for an hour after 5 wrong passphrases.'
  if (signer.key_has_passphrase !== false && !passphrase) return 'Type the passphrase of the signing key.'
  return null
}

/** The job's steps that apply (the two Orbit Setup steps are "skipped" when the job doesn't publish Setup). */
export function visibleSteps(job: SignJob): SignStep[] {
  return job.steps.filter((s) => s.state !== 'skipped')
}

/** A plain reason for a failed, expired or cancelled job. */
export function jobFailure(job: SignJob): string {
  if (job.state === 'cancelled') return 'Cancelled.'
  if (job.error_code === 'wrong_passphrase') return 'Wrong passphrase.'
  return job.error ?? 'The signer stopped with an error.'
}

function b64ToB64url(s: string): string {
  return s.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function bytesToB64(bytes: Uint8Array): string {
  let bin = ''
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i])
  return btoa(bin)
}

/**
 * Encrypts the passphrase for the signer: RSA-OAEP with SHA-256 over its UTF-8 bytes, base64. The Orbit Signer
 * decrypts it with .NET RSACng (RSAEncryptionPadding.OaepSHA256); infra/host/tests/Test-OrbitSigner.ps1 checks that
 * the two match. Needs a secure page (https or localhost): WebCrypto is not available otherwise.
 */
export async function encryptPassphrase(passphrase: string, keyN: string, keyE: string, subtle: SubtleCrypto | null = globalThis.crypto?.subtle ?? null): Promise<string> {
  if (!subtle) throw new Error('This browser can only encrypt on a secure page. Open the dashboard with https://.')
  const key = await subtle.importKey(
    'jwk',
    { kty: 'RSA', n: b64ToB64url(keyN), e: b64ToB64url(keyE), alg: 'RSA-OAEP-256', ext: true },
    { name: 'RSA-OAEP', hash: 'SHA-256' },
    false,
    ['encrypt'],
  )
  const data = new TextEncoder().encode(passphrase)
  try {
    const ct = await subtle.encrypt({ name: 'RSA-OAEP' }, key, data)
    return bytesToB64(new Uint8Array(ct))
  } finally {
    data.fill(0)
  }
}
