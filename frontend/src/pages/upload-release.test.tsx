// Upload release dialog (requests 138 + 145): the build-and-sign path step by step, the one-time pairing inside the
// dialog, errors in plain words, and the file path. The API is a stubbed fetch.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { SigningStatus, SignJob, SignerInfo } from '@/lib/signing'
import { UploadReleaseDialog } from './upload-release'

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
  publish_setup: true,
  state: 'running',
  steps: [
    { step: 'prepare', state: 'done', text: '' },
    { step: 'build', state: 'running', text: '' },
    { step: 'sign', state: 'waiting', text: '' },
    { step: 'upload', state: 'waiting', text: '' },
    { step: 'setup_server', state: 'waiting', text: '' },
    { step: 'setup_site', state: 'waiting', text: '' },
  ],
  error_code: null,
  error: null,
  cancel_requested: false,
  created_at: '2026-10-22T09:00:00Z',
  created_by: 'admin',
  picked_at: null,
  updated_at: '2026-10-22T09:00:30Z',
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
  server_url: 'https://orbit:8443',
  ...over,
})

function json(body: unknown, code = 200) {
  return new Response(JSON.stringify(body), { status: code, headers: { 'Content-Type': 'application/json' } })
}

function show(api: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => api(url, init))
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <TooltipProvider>
          <UploadReleaseDialog onClose={() => {}} />
        </TooltipProvider>
      </ToastProvider>
    </QueryClientProvider>,
  )
  return fetchMock
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Upload release dialog', () => {
  it('step 1: build is the default and says which version is ready', async () => {
    show(() => json(status()))
    expect(await screen.findByText(/is ready to build/)).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /Build and sign the newest PC Helper/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: /Upload a signed release file/ })).not.toBeChecked()
    expect(screen.getByText(/Step 1 of 3/)).toBeInTheDocument()
  })

  it('an already uploaded version stops at step 1 with the reason', async () => {
    show(() => json(status({ signer: signer({ main_version_released: true }) })))
    expect(await screen.findByRole('alert')).toHaveTextContent('already uploaded')
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()
  })

  it('step 2: the signing password with the eye, extra options folded away', async () => {
    show(() => json(status()))
    await screen.findByText(/is ready to build/)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    const pass = await screen.findByLabelText('Signing password')
    expect(pass).toHaveAttribute('type', 'password')
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(pass).toHaveAttribute('type', 'text')
    expect(screen.queryByRole('checkbox', { name: /Use for new installs/ })).toBeNull()
    expect(screen.getByRole('button', { name: 'Build and sign' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'More options' }))
    expect(screen.getByRole('checkbox', { name: /Use for new installs/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /Build Orbit Setup and update the download page/ })).toBeChecked()
    expect(screen.getByLabelText('Notes')).toHaveValue('PC Helper 0.7.2: USB drivers off')
  })

  it('not paired: pairs inside the dialog, then continues by itself when the signer is online', async () => {
    let paired = false
    show((url) => {
      if (url.endsWith('/pair-code'))
        return json(
          { code: 'ABCD-EFGH-JKLM-NPQR', expires_at: '2026-10-22T09:11:00Z', command: '.\\infra\\host\\signer\\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://orbit:8443' },
          201,
        )
      return json(paired ? status() : status({ paired: false, signer: null }))
    })
    await screen.findByText(/not paired yet/)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('This is needed only once.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Pair the Orbit PC' }))
    expect(await screen.findByLabelText('Command for the Orbit PC')).toHaveValue(
      '.\\infra\\host\\signer\\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://orbit:8443',
    )
    expect(screen.getByText(/Run it once on the Orbit PC, signed in as the operator/)).toBeInTheDocument()
    paired = true
    expect(await screen.findByLabelText('Signing password', {}, { timeout: 8000 })).toBeInTheDocument()
  }, 15_000)

  it('signer offline: says what to do and waits', async () => {
    show(() => json(status({ signer: signer({ online: false }) })))
    await screen.findByText(/signer is not running now/)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText(/Sign in to the Orbit PC as sujeet/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(await screen.findByRole('radio', { name: /Build and sign/ })).toBeInTheDocument()
  })

  it('Build and sign sends the ciphertext, never the password', async () => {
    const subtle = { importKey: vi.fn(async () => ({}) as CryptoKey), encrypt: vi.fn(async () => new Uint8Array([1, 2, 3]).buffer) }
    vi.stubGlobal('crypto', { subtle })
    let sent: unknown = null
    const fetchMock = show((url, init) => {
      if (url.endsWith('/agent-updates/signing/jobs') && init?.method === 'POST') {
        sent = JSON.parse(String(init.body))
        return json(job({ state: 'waiting' }), 201)
      }
      return json(status())
    })
    await screen.findByText(/is ready to build/)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.change(await screen.findByLabelText('Signing password'), { target: { value: 'my secret password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Build and sign' }))
    await waitFor(() => expect(sent).not.toBeNull())
    expect(sent).toEqual({
      version: '0.7.2',
      notes: 'PC Helper 0.7.2: USB drivers off',
      use_for_new_installs: true,
      publish_setup: true,
      enc_passphrase: 'AQID',
      key_id: '0123456789abcdef',
    })
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain('my secret password')
    expect(await screen.findByText(/Step 3 of 3/)).toBeInTheDocument()
  })

  it('a running job shows its steps (also when the dialog is opened again)', async () => {
    show(() => json(status({ job: job() })))
    const steps = await screen.findByRole('list', { name: 'Steps of PC Helper 0.7.2' })
    expect(steps).toHaveTextContent('Get the code from main: Done')
    expect(steps).toHaveTextContent('Build Orbit Setup: Running')
    expect(screen.getByRole('button', { name: 'Stop after this step' })).toBeInTheDocument()
  })

  it('a wrong signing password returns to step 2 with a plain message', async () => {
    const subtle = { importKey: vi.fn(async () => ({}) as CryptoKey), encrypt: vi.fn(async () => new Uint8Array([1]).buffer) }
    vi.stubGlobal('crypto', { subtle })
    let created = false
    show((url, init) => {
      if (url.endsWith('/agent-updates/signing/jobs') && init?.method === 'POST') {
        created = true
        return json(job({ state: 'waiting' }), 201)
      }
      return json(created ? status({ job: job({ state: 'failed', error_code: 'wrong_passphrase', error: 'Wrong passphrase', finished_at: '2026-10-22T09:00:50Z' }) }) : status())
    })
    await screen.findByText(/is ready to build/)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.change(await screen.findByLabelText('Signing password'), { target: { value: 'wrong' } })
    fireEvent.click(screen.getByRole('button', { name: 'Build and sign' }))
    expect(await screen.findByRole('alert', {}, { timeout: 5000 })).toHaveTextContent('The signing password is wrong. Type it again.')
    expect(screen.getByLabelText('Signing password')).toHaveValue('')
  }, 12_000)

  it('an old finished job is not shown again: the dialog opens at step 1', async () => {
    const done = job({
      state: 'done',
      finished_at: '2026-10-22T09:00:50Z',
      steps: job().steps.map((s) => ({ ...s, state: 'done' as const })),
      result: { version: '0.7.2', result: 'uploaded', key_id: '3ae7a2c9a01a78c3', installer_sha256: 'ab'.repeat(32), used_for_new_installs: true },
    })
    show(() => json(status({ job: done })))
    // A finished job is shown only for a job this dialog started; opened fresh it starts at step 1.
    expect(await screen.findByText(/is ready to build|already uploaded/)).toBeInTheDocument()
  })

  it('file path: only a .zip is taken, with the reason in words', async () => {
    show(() => json(status()))
    fireEvent.click(await screen.findByRole('radio', { name: /Upload a signed release file/ }))
    const input = screen.getByLabelText('Release file')
    fireEvent.change(input, { target: { files: [new File(['x'], 'notes.txt')] } })
    expect(await screen.findByText(/A release is a \.zip file/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Upload' })).toBeInTheDocument()
  })
})

