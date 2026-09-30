import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import {
  DEFAULT_MSI_ARGS,
  formatBytes,
  installSummary,
  kindFromFileName,
  MAX_UPLOAD_BYTES,
  uploadPackage,
  uploadQuery,
  validateUpload,
  type PackageMeta,
} from './software'

const meta: PackageMeta = { name: '7-Zip', version: '24.08', kind: 'msi', install_args: DEFAULT_MSI_ARGS, detect_name: '', notes: '' }

describe('software helpers', () => {
  it('knows the installer kind from the file name', () => {
    expect(kindFromFileName('7z2408-x64.MSI')).toBe('msi')
    expect(kindFromFileName('npp.8.6.Installer.x64.exe')).toBe('exe')
    expect(kindFromFileName('setup.zip')).toBeNull()
    expect(kindFromFileName('noextension')).toBeNull()
  })

  it('shows sizes in SI units', () => {
    expect(formatBytes(512)).toBe('512 bytes')
    expect(formatBytes(1_966_080)).toBe('2.0 MB')
    expect(formatBytes(740_000)).toBe('740 KB')
    expect(formatBytes(2_100_000_000)).toBe('2.1 GB')
    expect(formatBytes(null)).toBe('—')
  })

  it('checks the upload form', () => {
    const file = { name: 'a.msi', size: 100 }
    expect(validateUpload(meta, file)).toEqual({})
    expect(validateUpload(meta, null).file).toBe('Choose an installer file (.msi or .exe)')
    expect(validateUpload(meta, { name: 'a.zip', size: 1 }).file).toBe('Only .msi and .exe installers can be uploaded')
    expect(validateUpload(meta, { name: 'a.msi', size: 0 }).file).toBe('The file is empty')
    expect(validateUpload(meta, { name: 'a.msi', size: MAX_UPLOAD_BYTES + 1 }).file).toBe('The file is too large: at most 2 GB')
    const exe = { ...meta, kind: 'exe' as const, install_args: ' ' }
    expect(validateUpload(exe, { name: 'a.exe', size: 1 }).install_args).toContain('silent-install arguments')
    expect(validateUpload({ ...meta, name: ' ', version: '' }, file)).toEqual({ name: 'Give the software a name', version: 'Give the version' })
  })

  it('puts the metadata in the query string and leaves empty values out', () => {
    const q = new URLSearchParams(uploadQuery({ ...meta, name: ' 7-Zip ', notes: '' }, '7z2408-x64.msi'))
    expect(Object.fromEntries(q)).toEqual({
      name: '7-Zip',
      version: '24.08',
      kind: 'msi',
      install_args: '/qn /norestart',
      file_name: '7z2408-x64.msi',
    })
  })

  it('says what an install will do', () => {
    expect(installSummary({ kind: 'msi', install_args: '/qn /norestart', detect_name: '7-Zip 24' }, 3)).toBe(
      '3 devices · installs silently as SYSTEM (msiexec /i … /qn /norestart) · skips PCs that already have "7-Zip 24"',
    )
    expect(installSummary({ kind: 'exe', install_args: '/S', detect_name: null }, 1)).toBe(
      '1 device · installs silently as SYSTEM (the installer with /S)',
    )
  })
})

// A stand-in XMLHttpRequest: records what was sent and answers with the given status and body.
class FakeXhr {
  static last: FakeXhr | null = null
  static answer = { status: 201, body: '{"id":5,"name":"7-Zip"}' }
  method = ''
  url = ''
  headers: Record<string, string> = {}
  withCredentials = false
  status = 0
  responseText = ''
  sent: unknown = null
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  constructor() {
    FakeXhr.last = this
  }
  open(method: string, url: string) {
    this.method = method
    this.url = url
  }
  setRequestHeader(k: string, v: string) {
    this.headers[k] = v
  }
  send(body: unknown) {
    this.sent = body
    this.upload.onprogress?.({ lengthComputable: true, loaded: 50, total: 100 })
    this.status = FakeXhr.answer.status
    this.responseText = FakeXhr.answer.body
    this.onload?.()
  }
  abort() {
    this.onabort?.()
  }
}

describe('uploadPackage', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    FakeXhr.answer = { status: 201, body: '{"id":5,"name":"7-Zip"}' }
  })

  it('sends the file as application/octet-stream with progress', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const file = Object.assign(new Blob(['MSI']), { name: '7z.msi' })
    const progress: number[] = []
    const p = await uploadPackage(file, meta, (loaded, total) => progress.push(loaded / total))
    expect(p).toMatchObject({ id: 5 })
    const x = FakeXhr.last as FakeXhr
    expect(x.method).toBe('POST')
    expect(x.url.startsWith('/api/software/upload?name=7-Zip&version=24.08&kind=msi')).toBe(true)
    expect(x.headers['Content-Type']).toBe('application/octet-stream')
    expect(x.withCredentials).toBe(true)
    expect(x.sent).toBe(file)
    expect(progress).toEqual([0.5])
  })

  it("turns the server's error into an ApiError with its message and code", async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    FakeXhr.answer = { status: 409, body: '{"detail":"7-Zip 24.08 is already in the software library","code":"package_exists"}' }
    const file = Object.assign(new Blob(['MSI']), { name: '7z.msi' })
    const err = await uploadPackage(file, meta).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err).toMatchObject({ status: 409, code: 'package_exists', message: '7-Zip 24.08 is already in the software library' })
    FakeXhr.answer = { status: 502, body: '<html>bad gateway</html>' }
    await expect(uploadPackage(file, meta)).rejects.toMatchObject({ message: 'Upload failed (502)' })
  })

  it('stops when asked', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const ctrl = new AbortController()
    ctrl.abort()
    const file = Object.assign(new Blob(['MSI']), { name: '7z.msi' })
    await expect(uploadPackage(file, meta, undefined, ctrl.signal)).rejects.toMatchObject({ code: 'upload_cancelled' })
  })
})
