import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  breadcrumbs,
  collapseCrumbs,
  driveSpace,
  fileIcon,
  fileTypeLabel,
  formatSize,
  joinPath,
  nameProblem,
  parentPath,
  selectionSummary,
  sortEntries,
  tidyTypedPath,
  TransferQueue,
  uploadClashes,
  uploadFile,
  type FileEntry,
  type Transfer,
} from './files'
import { ApiError } from './api'

const e = (name: string, kind: FileEntry['kind'] = 'file', extra: Partial<FileEntry> = {}): FileEntry => ({
  name,
  kind,
  path: `C:\\x\\${name}`,
  size: kind === 'file' ? 10 : null,
  modified: null,
  free: null,
  drive_type: null,
  ...extra,
})

describe('paths', () => {
  it('builds Windows breadcrumbs from This PC down', () => {
    expect(breadcrumbs('windows', '')).toEqual([{ label: 'This PC', path: '' }])
    expect(breadcrumbs('windows', 'C:\\')).toEqual([
      { label: 'This PC', path: '' },
      { label: 'C:', path: 'C:\\' },
    ])
    expect(breadcrumbs('windows', 'C:\\Users\\sujeet').map((c) => c.path)).toEqual(['', 'C:\\', 'C:\\Users', 'C:\\Users\\sujeet'])
  })

  it('builds Linux breadcrumbs from /', () => {
    expect(breadcrumbs('linux', '/')).toEqual([{ label: '/', path: '/' }])
    expect(breadcrumbs('linux', '/home/asha')).toEqual([
      { label: '/', path: '/' },
      { label: 'home', path: '/home' },
      { label: 'asha', path: '/home/asha' },
    ])
  })

  it('collapses long breadcrumbs for phones', () => {
    const c = breadcrumbs('windows', 'C:\\Users\\sujeet\\Documents\\Reports')
    const short = collapseCrumbs(c, 4)
    expect(short.map((x) => x?.label ?? '…')).toEqual(['This PC', '…', 'Documents', 'Reports'])
    expect(collapseCrumbs(c.slice(0, 3), 4)).toHaveLength(3)
  })

  it('goes up and joins', () => {
    expect(parentPath('windows', 'C:\\Users\\x')).toBe('C:\\Users')
    expect(parentPath('windows', 'C:\\Users')).toBe('C:\\')
    expect(parentPath('windows', 'C:\\')).toBe('')
    expect(parentPath('windows', '')).toBeNull()
    expect(parentPath('linux', '/home/x')).toBe('/home')
    expect(parentPath('linux', '/home')).toBe('/')
    expect(parentPath('linux', '/')).toBeNull()
    expect(joinPath('windows', '', 'D:')).toBe('D:\\')
    expect(joinPath('windows', 'C:\\', 'Users')).toBe('C:\\Users')
    expect(joinPath('windows', 'C:\\Users', 'x')).toBe('C:\\Users\\x')
    expect(joinPath('linux', '/', 'home')).toBe('/home')
    expect(joinPath('linux', '/home', 'x')).toBe('/home/x')
  })

  it('tidies a typed or pasted path', () => {
    expect(tidyTypedPath('windows', '"c:/Users//sujeet/"')).toBe('C:\\Users\\sujeet')
    expect(tidyTypedPath('windows', 'd:')).toBe('D:\\')
    expect(tidyTypedPath('windows', '  ')).toBe('')
    expect(tidyTypedPath('windows', 'This PC')).toBe('')
    expect(tidyTypedPath('windows', 'Users')).toBe('Users') // the server says why it isn't a path
    expect(tidyTypedPath('linux', '/home//x/')).toBe('/home/x')
    expect(tidyTypedPath('linux', '')).toBe('/')
  })
})

describe('names', () => {
  it('checks new names like the server', () => {
    expect(nameProblem('windows', 'Report 2026.xlsx')).toBeNull()
    expect(nameProblem('windows', '  ')).toBe('Type a name')
    expect(nameProblem('windows', 'a:b?')).toBe('A name can’t contain : ?')
    expect(nameProblem('windows', 'notes.')).toMatch(/end with a dot/)
    expect(nameProblem('windows', 'CON')).toMatch(/Windows keeps/)
    expect(nameProblem('windows', 'lpt1.txt')).toMatch(/Windows keeps/)
    expect(nameProblem('windows', '..')).toMatch(/can't be used/)
    expect(nameProblem('linux', 'a:b?')).toBeNull()
    expect(nameProblem('linux', 'a/b')).toMatch(/\//)
    expect(nameProblem('windows', 'x'.repeat(256))).toMatch(/too long/)
  })

  it('finds upload clashes, without case on Windows', () => {
    const entries = [e('Report.xlsx'), e('Photos', 'folder')]
    expect(uploadClashes('windows', ['report.XLSX', 'photos', 'new.txt'], entries)).toEqual({
      replace: ['report.XLSX'],
      blocked: ['photos'],
    })
    expect(uploadClashes('linux', ['report.XLSX'], entries)).toEqual({ replace: [], blocked: [] })
  })
})

describe('sorting', () => {
  const list = [
    e('b10.txt', 'file', { size: 5, modified: '2026-10-01T10:00:00Z' }),
    e('B2.txt', 'file', { size: 50, modified: '2026-10-03T10:00:00Z' }),
    e('zeta', 'folder', { modified: '2026-01-01T00:00:00Z' }),
    e('alpha', 'folder', { modified: '2026-10-04T00:00:00Z' }),
    e('photo.png', 'file', { size: 20, modified: '2026-10-02T10:00:00Z' }),
  ]
  const names = (xs: FileEntry[]) => xs.map((x) => x.name)

  it('keeps folders first and sorts names naturally, both ways', () => {
    expect(names(sortEntries(list, { key: 'name', dir: 'asc' }))).toEqual(['alpha', 'zeta', 'B2.txt', 'b10.txt', 'photo.png'])
    expect(names(sortEntries(list, { key: 'name', dir: 'desc' }))).toEqual(['zeta', 'alpha', 'photo.png', 'b10.txt', 'B2.txt'])
  })

  it('sorts by size, date and type', () => {
    expect(names(sortEntries(list, { key: 'size', dir: 'desc' })).slice(2)).toEqual(['B2.txt', 'photo.png', 'b10.txt'])
    expect(names(sortEntries(list, { key: 'modified', dir: 'asc' }))).toEqual(['zeta', 'alpha', 'b10.txt', 'photo.png', 'B2.txt'])
    expect(names(sortEntries(list, { key: 'type', dir: 'asc' })).slice(2)).toEqual(['photo.png', 'B2.txt', 'b10.txt'])
  })

  it('does not change the list it gets', () => {
    const copy = [...list]
    sortEntries(list, { key: 'size', dir: 'asc' })
    expect(list).toEqual(copy)
  })
})

describe('types, icons and sizes', () => {
  it('labels and icons by extension', () => {
    expect(fileTypeLabel(e('a.xlsx'))).toBe('Excel workbook')
    expect(fileIcon(e('a.xlsx'))).toBe('sheet')
    expect(fileTypeLabel(e('scan.PNG'))).toBe('PNG image')
    expect(fileIcon(e('scan.PNG'))).toBe('image')
    expect(fileTypeLabel(e('backup.zip'))).toBe('Compressed (zip) folder')
    expect(fileTypeLabel(e('setup.exe'))).toBe('Application')
    expect(fileIcon(e('setup.msi'))).toBe('app')
    expect(fileTypeLabel(e('trade.dat'))).toBe('DAT file')
    expect(fileTypeLabel(e('README'))).toBe('File')
    expect(fileTypeLabel(e('.gitignore'))).toBe('File')
    expect(fileTypeLabel(e('Docs', 'folder'))).toBe('File folder')
  })

  it('names drives by type', () => {
    expect(fileTypeLabel(e('C:', 'drive', { drive_type: 'FIXED' }))).toBe('Local disk')
    expect(fileIcon(e('E:', 'drive', { drive_type: 'REMOVABLE' }))).toBe('usb')
    expect(fileTypeLabel(e('E:', 'drive', { drive_type: 'REMOVABLE' }))).toBe('USB drive')
    expect(fileTypeLabel(e('Z:', 'drive', { drive_type: 'NETWORK' }))).toBe('Network drive')
    expect(fileTypeLabel(e('C:', 'drive'))).toBe('Local disk')
  })

  it('formats sizes in SI units', () => {
    expect(formatSize(null)).toBe('—')
    expect(formatSize(0)).toBe('0 B')
    expect(formatSize(999)).toBe('999 B')
    expect(formatSize(4_200)).toBe('4.2 KB')
    expect(formatSize(13_000_000)).toBe('13.0 MB')
    expect(formatSize(1_600_000_000)).toBe('1.6 GB')
    expect(formatSize(256_000_000_000)).toBe('256 GB')
    expect(driveSpace({ size: 256_000_000_000, free: 120_000_000_000 })).toBe('120 GB free of 256 GB')
    expect(driveSpace({ size: null, free: null })).toBeNull()
  })

  it('summarises the selection', () => {
    const list = [e('a.txt', 'file', { size: 1500 }), e('b.txt', 'file', { size: 2500 }), e('Docs', 'folder')]
    expect(selectionSummary(list, new Set())).toBe('3 items')
    expect(selectionSummary(list, new Set(['a.txt', 'b.txt']))).toBe('3 items, 2 selected (4.0 KB)')
    expect(selectionSummary(list, new Set(['Docs']))).toBe('3 items, 1 selected')
    expect(selectionSummary([e('x')], new Set())).toBe('1 item')
  })
})

describe('upload', () => {
  afterEach(() => vi.unstubAllGlobals())

  class FakeXhr {
    static last: FakeXhr | null = null
    method = ''
    url = ''
    headers: Record<string, string> = {}
    body: unknown = null
    status = 0
    responseText = ''
    response: unknown = null
    withCredentials = false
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
      this.body = body
    }
    abort() {
      this.onabort?.()
    }
  }

  it('sends the file raw to the session upload path with progress', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const progress: number[] = []
    const file = Object.assign(new Blob(['hello']), { name: 'a b.txt' })
    const p = uploadFile(7, 'sess_123456', 'C:\\Users\\x', file, { overwrite: true, onProgress: (l) => progress.push(l) })
    const x = FakeXhr.last!
    expect(x.method).toBe('POST')
    expect(x.url).toBe('/api/devices/7/files/sessions/sess_123456/upload?path=C%3A%5CUsers%5Cx&name=a+b.txt&overwrite=true')
    expect(x.headers['Content-Type']).toBe('application/octet-stream')
    expect(x.body).toBe(file)
    x.upload.onprogress?.({ lengthComputable: true, loaded: 3, total: 5 })
    x.status = 201
    x.responseText = JSON.stringify(e('a b.txt'))
    x.onload?.()
    await expect(p).resolves.toMatchObject({ name: 'a b.txt' })
    expect(progress).toEqual([3])
  })

  it('reports the server reason and a cancel', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const file = Object.assign(new Blob(['x']), { name: 'x.txt' })
    const p = uploadFile(7, 'sess_123456', 'C:\\', file)
    const x = FakeXhr.last!
    x.status = 409
    x.responseText = JSON.stringify({ detail: 'There is already a file named "x.txt" here', code: 'file_exists' })
    x.onload?.()
    await expect(p).rejects.toMatchObject({ status: 409, code: 'file_exists', message: 'There is already a file named "x.txt" here' })
    const ctrl = new AbortController()
    const q = uploadFile(7, 'sess_123456', 'C:\\', file, { signal: ctrl.signal })
    ctrl.abort()
    await expect(q).rejects.toMatchObject({ code: 'cancelled' })
  })
})

describe('transfer queue', () => {
  const tick = () => new Promise((r) => setTimeout(r, 0))
  const nt = (name: string, kind: 'upload' | 'download' = 'download') => ({ kind, name, folder: 'C:\\x', path: `C:\\x\\${name}`, total: 10 })

  it('runs one transfer at a time, in order, with progress', async () => {
    const started: string[] = []
    const finish: ((how: 'done') => void)[] = []
    const q = new TransferQueue((t, _signal, progress) => {
      started.push(t.name)
      progress(4, 10)
      return new Promise((resolve) => finish.push(resolve))
    })
    const settled: [string, unknown][] = []
    q.onSettled((t, e) => settled.push([t.name, e]))
    q.add([nt('a'), nt('b')])
    await tick()
    expect(started).toEqual(['a'])
    expect(q.snapshot().map((t) => [t.name, t.state, t.loaded])).toEqual([
      ['a', 'running', 4],
      ['b', 'queued', 0],
    ])
    finish[0]('done')
    await tick()
    await tick()
    expect(started).toEqual(['a', 'b'])
    expect(q.snapshot()[0]).toMatchObject({ state: 'done', loaded: 10 })
    expect(settled).toEqual([['a', null]])
  })

  it('cancels waiting and running transfers, and reports failures', async () => {
    const q = new TransferQueue(
      (t, signal) =>
        new Promise((_resolve, reject) => {
          if (t.name === 'bad') reject(new ApiError(409, 'The PC refused', 'windows_refused'))
          signal.addEventListener('abort', () => reject(new ApiError(0, 'Download cancelled', 'cancelled')))
        }),
    )
    q.add([nt('run'), nt('wait'), nt('bad')])
    await tick()
    const [run, wait] = q.snapshot()
    q.cancel(wait.id)
    q.cancel(run.id)
    await tick()
    await tick()
    await tick()
    const states = (xs: Transfer[]) => xs.map((t) => [t.name, t.state, t.error ?? null])
    expect(states(q.snapshot())).toEqual([
      ['run', 'cancelled', null],
      ['wait', 'cancelled', null],
      ['bad', 'failed', 'The PC refused'],
    ])
    q.clearFinished()
    expect(q.snapshot()).toEqual([])
  })

  it('starts again after React mounts the page a second time', async () => {
    const started: string[] = []
    const q = new TransferQueue((t) => {
      started.push(t.name)
      return Promise.resolve('done')
    })
    q.dispose() // development mode: mount, unmount, mount
    q.revive()
    q.add([nt('a')])
    await tick()
    expect(started).toEqual(['a'])
  })

  it('fails what waits when the session ends', async () => {
    const q = new TransferQueue(() => new Promise(() => undefined))
    q.add([nt('a'), nt('b')])
    await tick()
    q.stop('The file session ended')
    q.add([nt('c')])
    expect(q.snapshot().map((t) => [t.name, t.state])).toEqual([
      ['a', 'running'],
      ['b', 'failed'],
      ['c', 'failed'],
    ])
    expect(q.snapshot()[2].error).toBe('The file session ended')
  })
})