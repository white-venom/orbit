// Admin → Agent updates → Signing (request 138): each state of the tab, and "Sign and publish" sending only the
// encrypted passphrase. The API is a stubbed fetch.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { SigningStatus, SignJob, SignerInfo } from '@/lib/signing'
import { SigningTab } from './agent-signing'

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
    { step: 'prepare', state: 'done', text: 'origin/main at abc1234, PC Helper 0.7.2' },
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
  picked_at: '2026-10-22T09:00:03Z',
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
  server_url: 'https://192.168.5.67:8443',
  ...over,
})

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function show(api: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => api(url, init))
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  // The checkboxes (Radix) measure themselves; jsdom has no ResizeObserver.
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
          <SigningTab />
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

describe('Signing tab', () => {
  it('not paired: explains the steps and makes a pairing code with the command', async () => {
    show((url) =>
      url.endsWith('/pair-code')
        ? json({ code: 'ABCD-EFGH-JKLM-NPQR', expires_at: '2026-10-22T09:11:00Z', command: '.\\infra\\host\\signer\\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://192.168.5.67:8443' }, 201)
        : json(status({ paired: false, signer: null })),
    )
    expect(await screen.findByText('Not paired')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Pair the signer' }))
    const cmd = await screen.findByLabelText('Command for the Orbit PC')
    expect(cmd).toHaveValue('.\\infra\\host\\signer\\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR -Server https://192.168.5.67:8443')
    expect(screen.getByText(/works once, until/)).toBeInTheDocument()
  })

  it('offline: says when it was last seen and what to do', async () => {
    show(() => json(status({ signer: signer({ online: false }) })))
    expect(await screen.findByText('Signer offline')).toBeInTheDocument()
    expect(screen.getByText(/Sign in to the Orbit PC as sujeet/)).toBeInTheDocument()
  })

  it('ready: version from main, notes prefilled, passphrase with the eye, both ticks on', async () => {
    show(() => json(status()))
    expect(await screen.findByText('Signer ready')).toBeInTheDocument()
    expect(screen.getByText('0.7.2')).toBeInTheDocument()
    expect(screen.getByLabelText('Notes')).toHaveValue('PC Helper 0.7.2: USB drivers off')
    const pass = screen.getByLabelText('Signing key passphrase')
    expect(pass).toHaveAttribute('type', 'password')
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(pass).toHaveAttribute('type', 'text')
    expect(screen.getByRole('checkbox', { name: /Use for new installs/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /Publish Orbit Setup/ })).toBeChecked()
    // No passphrase yet: the button waits and says why.
    expect(screen.getByRole('button', { name: 'Sign and publish' })).toBeDisabled()
    expect(screen.getByText('Type the passphrase of the signing key.')).toBeInTheDocument()
  })

  it('already released: nothing to sign', async () => {
    show(() => json(status({ signer: signer({ main_version_released: true }) })))
    expect(await screen.findByText('Already released')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign and publish' })).toBeDisabled()
  })

  it('Sign and publish sends the ciphertext, never the passphrase', async () => {
    const subtle = {
      importKey: vi.fn(async () => ({}) as CryptoKey),
      encrypt: vi.fn(async () => new Uint8Array([1, 2, 3]).buffer),
    }
    vi.stubGlobal('crypto', { subtle })
    let sent: unknown = null
    const fetchMock = show((url, init) => {
      if (url.endsWith('/agent-updates/signing/jobs') && init?.method === 'POST') {
        sent = JSON.parse(String(init.body))
        return json(job({ state: 'waiting', steps: job().steps.map((s) => ({ ...s, state: 'waiting', text: '' })) }), 201)
      }
      return json(status())
    })
    fireEvent.change(await screen.findByLabelText('Signing key passphrase'), { target: { value: 'my secret passphrase' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign and publish' }))
    await waitFor(() => expect(sent).not.toBeNull())
    expect(sent).toEqual({
      version: '0.7.2',
      notes: 'PC Helper 0.7.2: USB drivers off',
      use_for_new_installs: true,
      publish_setup: true,
      enc_passphrase: 'AQID',
      key_id: '0123456789abcdef',
    })
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain('my secret passphrase')
    expect(subtle.encrypt).toHaveBeenCalledOnce()
  })

  it('running: the steps with their state, and Stop after this step', async () => {
    show(() => json(status({ job: job() })))
    const steps = await screen.findByRole('list', { name: 'Steps of PC Helper 0.7.2' })
    expect(steps).toHaveTextContent('Get the code from main: Done')
    expect(steps).toHaveTextContent('Build Orbit Setup: Running')
    expect(steps).toHaveTextContent('Publish the Orbit Setup download page: Waiting')
    expect(screen.getByRole('button', { name: 'Stop after this step' })).toBeInTheDocument()
  })

  it('failed: the plain reason and Try again', async () => {
    const failed = job({ state: 'failed', error_code: 'wrong_passphrase', error: 'Wrong passphrase', finished_at: '2026-10-22T09:00:50Z' })
    show(() => json(status({ job: failed })))
    expect(await screen.findByRole('alert')).toHaveTextContent('Wrong passphrase.')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByLabelText('Signing key passphrase')).toHaveValue('')
  })

  it('done: published, then back to the form', async () => {
    const done = job({
      state: 'done',
      finished_at: '2026-10-22T09:00:50Z',
      steps: job().steps.map((s) => ({ ...s, state: 'done' })),
      result: { version: '0.7.2', result: 'uploaded', key_id: '3ae7a2c9a01a78c3', installer_sha256: 'ab'.repeat(32), used_for_new_installs: true },
    })
    show(() => json(status({ job: done, signer: signer({ main_version_released: true }) })))
    expect(await screen.findByText('PC Helper 0.7.2 is signed and published.')).toBeInTheDocument()
    expect(screen.getByText(/New installs get it/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(await screen.findByText('Already released')).toBeInTheDocument()
  })
})
