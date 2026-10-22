// "Upload release" dialog (requests 138 + 145): the step logic and the plain-words error messages, without React.
// Two ways to publish: build and sign the newest PC Helper on the Orbit PC (the Orbit Signer), or upload a release
// file that was built and signed elsewhere. Backend codes: routers/signing.py, routers/agent_updates.py (upload),
// app/release_signing.py, app/agent_releases.py.
import type { SigningStatus } from './signing'

export type UploadMode = 'build' | 'file'
/** what: choose | pair: the Orbit PC is not ready | password: signing password | working: progress | done. */
export type UploadStage = 'what' | 'pair' | 'password' | 'working' | 'done'

/** The Orbit PC's signer can take a job now. */
export function signerReady(s: SigningStatus | undefined): boolean {
  return !!s && s.paired && !!s.signer && s.signer.online
}

/** After "Next" on step 1. */
export function stageAfterChoice(mode: UploadMode, s: SigningStatus | undefined): UploadStage {
  if (mode === 'file') return 'working'
  return signerReady(s) ? 'password' : 'pair'
}

/** On the pairing step the dialog continues by itself as soon as the signer is online. */
export function stageWhilePairing(stage: UploadStage, s: SigningStatus | undefined): UploadStage {
  return stage === 'pair' && signerReady(s) ? 'password' : stage
}

/** The little "Step 2 of 3" line. */
export function stepCounter(mode: UploadMode, stage: UploadStage): string {
  const total = mode === 'build' ? 3 : 2
  const n = stage === 'what' ? 1 : stage === 'pair' || stage === 'password' ? 2 : mode === 'build' ? 3 : 2
  return `Step ${n} of ${total}`
}

/** Why "Build and sign" can't start yet (null: it can). */
export function buildBlocker(s: SigningStatus | undefined): string | null {
  if (!s) return 'Checking the Orbit PC…'
  const signer = s.signer
  if (!signer) return null // goes to the pairing step
  if (signer.main_version_released)
    return `PC Helper ${signer.main_version} is already uploaded. Versions never change: raise agent\\VERSION on main to build a new one.`
  if (!signer.main_version && signer.online) return 'The Orbit PC has not told the newest PC Helper version yet. Wait a moment.'
  if (s.locked_until && Date.parse(s.locked_until) > Date.parse(s.as_of)) return 'Signing is locked for an hour after 5 wrong signing passwords.'
  return null
}

export interface Failure {
  message: string
  /** The step the "Try again" / "Back" button returns to. */
  back: 'what' | 'password'
}

interface ErrorLike {
  status?: number
  code?: string
  message?: string
}

const FILE_REFUSED = 'This is not a signed Orbit release that the PCs trust. Build it again with New-OrbitRelease.ps1 on the Orbit PC and pick the new file.'
const VERSION_DONE = 'This version is already uploaded. Versions never change: raise the version number and build again.'

/** Every backend code these two flows can return, in plain words. Unknown errors show the server's own text. */
export function explainError(e: ErrorLike | null | undefined): Failure {
  const code = e?.code
  const status = e?.status
  const detail = (e?.message ?? '').trim()
  switch (code) {
    case 'wrong_passphrase':
      return { message: 'The signing password is wrong. Type it again.', back: 'password' }
    case 'too_many_wrong_passphrases':
      return { message: 'Signing is locked for an hour after 5 wrong signing passwords. Try again later.', back: 'what' }
    case 'signer_offline':
      return { message: "The Orbit PC's signer is not running. Sign in to the Orbit PC as the operator, then try again.", back: 'what' }
    case 'not_paired':
    case 'signer_auth_required':
      return { message: "The Orbit PC is not paired yet. Choose \"Build and sign\" again to pair it (needed only once).", back: 'what' }
    case 'signer_changed':
      return { message: 'The Orbit PC was paired again while this window was open. Go back and start again.', back: 'what' }
    case 'job_running':
      return { message: 'A signing job is already running. Wait until it ends.', back: 'what' }
    case 'version_changed':
      return { message: 'The newest PC Helper version changed while this window was open. Go back and start again.', back: 'what' }
    case 'already_released':
    case 'version_exists':
    case 'release_exists':
    case 'installer_exists':
      return { message: VERSION_DONE, back: 'what' }
    case 'bad_signature':
    case 'bad_package':
    case 'bad_release':
    case 'bad_installer':
    case 'not_a_release':
    case 'installer_mismatch':
    case 'unsafe_path':
      return { message: `${FILE_REFUSED}${detail ? ` (${detail})` : ''}`, back: 'what' }
    case 'no_trusted_key':
      return { message: 'The Orbit server has no trusted signing key yet. Publish one version from the Orbit PC first.', back: 'what' }
    case 'wrong_version':
      return { message: 'The file holds a different version than the one being built. Orbit stored nothing.', back: 'what' }
    case 'too_large':
      return { message: 'The file is too large for a release.', back: 'what' }
    case 'not_enough_space':
      return { message: 'The Orbit server does not have enough free disk space for this release.', back: 'what' }
    case 'upload_failed':
      return { message: 'The upload stopped because the connection to Orbit was lost. Check the network and try again.', back: 'what' }
    case 'upload_cancelled':
      return { message: 'The upload was stopped.', back: 'what' }
    case 'step_up_cancelled':
      return { message: "Nothing was sent: the \"Confirm it's you\" window was closed. Try again and enter your admin password.", back: 'what' }
    case 'step_up_required':
      return { message: "Your \"Confirm it's you\" time ran out. Try again and enter your admin password.", back: 'what' }
    case 'office_only':
      return { message: 'Signing works only from inside the office network.', back: 'what' }
    case 'bad_pair_code':
      return { message: 'The pairing code is wrong or was already used. Make a new code.', back: 'what' }
    case 'too_many_requests':
      return { message: 'Too many tries in a short time. Wait a minute and try again.', back: 'what' }
    case 'validation_error':
      return { message: detail || 'Orbit did not accept that. Check the entries and try again.', back: 'what' }
  }
  if (status === 413) return { message: 'The file is too large for a release.', back: 'what' }
  if (status === 429) return { message: 'Too many tries in a short time. Wait a minute and try again.', back: 'what' }
  if (status === 401 || status === 403) return { message: 'Only a super admin can upload a release. Sign in again if your session ended.', back: 'what' }
  if (status === 0) return { message: 'The connection to Orbit was lost. Check the network and try again.', back: 'what' }
  return { message: detail || 'Something went wrong. Try again.', back: 'what' }
}

/** A failed signing job (the signer's own error code) as a Failure. */
export function explainJobFailure(job: { state: string; error_code: string | null; error: string | null }): Failure {
  if (job.state === 'cancelled') return { message: 'Stopped. Nothing was published.', back: 'what' }
  if (job.state === 'expired') return { message: "The Orbit PC's signer did not pick the job up in time. Sign in to the Orbit PC as the operator and try again.", back: 'what' }
  if (job.error_code) return explainError({ code: job.error_code, message: job.error ?? '' })
  return { message: job.error ?? 'The signer stopped with an error.', back: 'what' }
}
