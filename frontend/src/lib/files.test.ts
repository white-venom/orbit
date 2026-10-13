import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  breadcrumbs,
  buildUploadTree,
  collapseCrumbs,
  conflictPlan,
  driveSpace,
  dropEntries,
  fileIcon,
  fileTypeLabel,
  folderUploadProblem,
  followBrowserDownload,
  formatSize,
  joinPath,
  MAX_FAILS_IN_A_ROW,
  nameProblem,
  parentPath,
  retryWhileBusy,
  runFolderUpload,
  runZipDownload,
  selectionSummary,
  sortEntries,
  tidyTypedPath,
  timeWarning,
  TransferQueue,
  treeFromDirectoryPick,
  treeFromDrop,
  uploadClashes,
  uploadFile,
  waitUntilFree,
  WAITING_NOTE,
  type DropEntry,
  type FileEntry,
  type Transfer,
  type ZipJob,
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

  it('passes folder details along with the progress', async () => {
    let finish: (how: 'done') => void = () => undefined
    const q = new TransferQueue((_t, _signal, progress) => {
      progress(5, 20, { files: 3, filesDone: 1, current: 'A/b.txt', currentPct: 40 })
      return new Promise((resolve) => (finish = resolve))
    })
    q.add([{ ...nt('Reports', 'upload'), kind: 'upload-folder' }])
    await tick()
    expect(q.snapshot()[0]).toMatchObject({ loaded: 5, total: 20, files: 3, filesDone: 1, current: 'A/b.txt', currentPct: 40 })
    finish('done')
    await tick()
    await tick()
    expect(q.snapshot()[0]).toMatchObject({ state: 'done', loaded: 20 })
  })
})

// ---- folders ----------------------------------------------------------------------------------------------------

const file = (name: string, size = 1, rel = '') =>
  Object.assign(new File([new Uint8Array(size)], name), rel ? { webkitRelativePath: rel } : {}) as File

describe('folder upload: the tree', () => {
  it('builds the tree of a folder picked with webkitdirectory', () => {
    const tree = treeFromDirectoryPick([
      file('b.txt', 2, 'Reports/2026/b.txt'),
      file('a.txt', 3, 'Reports/a.txt'),
      file('c.txt', 4, 'Reports/2026/Q2/c.txt'),
    ])
    expect(tree.roots).toEqual(['Reports'])
    expect(tree.folders).toEqual(['Reports', 'Reports/2026', 'Reports/2026/Q2'])
    expect(tree.files.map((f) => f.path)).toEqual(['Reports/2026/b.txt', 'Reports/2026/Q2/c.txt', 'Reports/a.txt'])
    expect(tree.bytes).toBe(9)
    expect(tree.more).toBe(false)
  })

  it('keeps empty folders, tidies paths and lists the top names in order', () => {
    const tree = buildUploadTree([{ path: '\\x\\1.txt', file: file('1.txt') }, { path: 'top.txt', file: file('top.txt') }], ['x/empty/', 'y'])
    expect(tree.roots).toEqual(['x', 'top.txt', 'y'])
    expect(tree.folders).toEqual(['x', 'y', 'x/empty'])
    expect(tree.files.map((f) => f.path)).toEqual(['top.txt', 'x/1.txt'])
  })

  // A fake of the browser's FileSystemEntry API: readEntries gives batches (like Chrome's 100) and then [].
  const fileEntry = (name: string, size = 1): DropEntry => ({ isFile: true, isDirectory: false, name, file: (ok) => ok(file(name, size)) })
  const dirEntry = (name: string, children: DropEntry[], batch = 2): DropEntry => ({
    isFile: false,
    isDirectory: true,
    name,
    createReader: () => {
      let at = 0
      return {
        readEntries: (ok) => {
          const out = children.slice(at, at + batch)
          at += batch
          setTimeout(() => ok(out), 0)
        },
      }
    },
  })

  it('walks dropped folders, reading every batch of entries', async () => {
    const dropped = [
      dirEntry('Photos', [fileEntry('1.jpg', 5), fileEntry('2.jpg', 5), fileEntry('3.jpg', 5), dirEntry('Old', [fileEntry('0.jpg')]), dirEntry('Empty', [])]),
      fileEntry('notes.txt', 2),
    ]
    const tree = await treeFromDrop(dropped)
    expect(tree.roots).toEqual(['Photos', 'notes.txt'])
    expect(tree.folders).toEqual(['Photos', 'Photos/Empty', 'Photos/Old'])
    expect(tree.files.map((f) => f.path)).toEqual(['notes.txt', 'Photos/1.jpg', 'Photos/2.jpg', 'Photos/3.jpg', 'Photos/Old/0.jpg'])
    expect(tree.bytes).toBe(18)
  })

  it('stops reading a drop over the file limit', async () => {
    const tree = await treeFromDrop([dirEntry('Big', [fileEntry('a'), fileEntry('b'), fileEntry('c')])], 2)
    expect(tree.files).toHaveLength(2)
    expect(tree.more).toBe(true)
  })

  it('takes the entries of a drop while it happens', () => {
    const entry = fileEntry('x.txt')
    const items = [
      { kind: 'file', webkitGetAsEntry: () => entry },
      { kind: 'string', webkitGetAsEntry: () => null },
      { kind: 'file', webkitGetAsEntry: () => null },
    ] as unknown as DataTransferItem[]
    expect(dropEntries(items)).toEqual([entry])
    expect(dropEntries(null)).toEqual([])
  })

  it('says why a folder cannot be uploaded', () => {
    const limits = { maxFiles: 2, maxBytes: 2 * 1024 ** 3, maxFileBytes: 2 * 1024 ** 3 }
    const tree = (paths: string[], size = 1) => buildUploadTree(paths.map((p) => ({ path: p, file: file('f', size) })))
    expect(folderUploadProblem('windows', tree(['A/a.txt', 'A/b.txt']), limits)).toBeNull()
    expect(folderUploadProblem('windows', buildUploadTree([]), limits)).toBe('Nothing to upload: the folder is empty')
    expect(folderUploadProblem('windows', tree(['a', 'b', 'c']), limits)).toBe(
      'This has 3 files. At most 2 files can be uploaded at once: pick fewer folders, or do the folders one at a time.',
    )
    expect(folderUploadProblem('windows', { ...tree(['a']), more: true }, { ...limits, maxFiles: 5000 })).toMatch(
      /^This has more than 5,000 files\. At most 5,000 files/,
    )
    expect(folderUploadProblem('windows', tree(['a'], 3000), { ...limits, maxBytes: 2000 })).toMatch(/^This is 3\.0 KB\. At most 2\.0 KB/)
    expect(folderUploadProblem('windows', { ...tree(['a']), bytes: 3 * 1024 ** 3 }, limits)).toMatch(/At most 2 GB can be uploaded/)
    expect(folderUploadProblem('windows', tree(['A/x'], 10), { ...limits, maxFileBytes: 5 })).toMatch(/“A\/x” is too big/)
    expect(folderUploadProblem('windows', tree(['a:b/CON', 'ok/fine.txt']), limits)).toBe(
      'These names can’t be used on the PC: a:b, CON. Rename them and try again.',
    )
    expect(folderUploadProblem('linux', tree(['a:b/x']), limits)).toBeNull()
  })
})

describe('folder upload: files already on the PC', () => {
  const tree = buildUploadTree(
    ['Proj/a.txt', 'Proj/sub/b.txt', 'Proj/c.txt'].map((p) => ({ path: p, file: file(p.split('/').pop()!, 2) })),
  )

  it('replaces all, skips the existing ones, or cancels', () => {
    const existing = ['proj/A.TXT', 'Proj/sub/b.txt'] // Windows names compare without case
    const replace = conflictPlan('windows', 'C:\\Users\\x', tree, existing, 'replace')!
    expect(replace.skipped).toBe(0)
    expect(replace.send.map((p) => [p.folder, p.name])).toEqual([
      ['C:\\Users\\x\\Proj', 'a.txt'],
      ['C:\\Users\\x\\Proj', 'c.txt'],
      ['C:\\Users\\x\\Proj\\sub', 'b.txt'],
    ])
    const skip = conflictPlan('windows', 'C:\\Users\\x', tree, existing, 'skip')!
    expect(skip.skipped).toBe(2)
    expect(skip.send.map((p) => p.path)).toEqual(['Proj/c.txt'])
    expect(conflictPlan('windows', 'C:\\Users\\x', tree, existing, 'cancel')).toBeNull()
    expect(conflictPlan('linux', '/home/x', tree, existing, 'skip')!.send.map((p) => p.folder)).toEqual([
      '/home/x/Proj',
      '/home/x/Proj',
    ]) // case counts on Linux: only Proj/sub/b.txt is skipped
  })

  const folderTransfer = (choice: 'replace' | 'skip'): Transfer => ({
    id: 1,
    kind: 'upload-folder',
    name: 'Proj',
    folder: 'C:\\Users\\x',
    path: '',
    total: tree.bytes,
    loaded: 0,
    state: 'running',
    tree,
    choice,
  })

  it('uploads the files one by one with the batch, and names the ones that failed', async () => {
    const sent: [string, string, string | undefined][] = []
    const finished: boolean[] = []
    const api = {
      start: vi.fn().mockResolvedValue({ upload_id: 'u1', files: 3, folders_created: 2, skip: ['Proj/c.txt'], seconds_left: 3600 }),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      finish: vi.fn((_d: number, _s: string, _id: string, cancelled: boolean) => {
        finished.push(cancelled)
        return Promise.resolve({ files: 3, uploaded: 1, skipped: 1, failed: 1, bytes: 2 })
      }),
      upload: vi.fn((_d: number, _s: string, folder: string, _f: Blob, o: { name?: string; batch?: string; onProgress?: (l: number, t: number) => void } = {}) => {
        sent.push([folder, o.name ?? '', o.batch])
        o.onProgress?.(1, 2)
        if (o.name === 'b.txt') return Promise.reject(new ApiError(409, 'Windows did not let Orbit write this file', 'windows_refused'))
        return Promise.resolve(e(o.name ?? ''))
      }),
    }
    const updates: Partial<Transfer>[] = []
    const run = runFolderUpload(
      7,
      'sess',
      'windows',
      folderTransfer('skip'),
      new AbortController().signal,
      (loaded, total, d) => updates.push({ loaded, total, ...d }),
      api as never,
    )
    await expect(run).rejects.toMatchObject({
      code: 'some_failed',
      message: '1 of 2 files failed: Proj/sub/b.txt (Windows did not let Orbit write this file)',
    })
    expect(api.start).toHaveBeenCalledWith(7, 'sess', 'C:\\Users\\x', tree, 'skip')
    expect(sent).toEqual([
      ['C:\\Users\\x\\Proj', 'a.txt', 'u1'],
      ['C:\\Users\\x\\Proj\\sub', 'b.txt', 'u1'],
    ])
    expect(finished).toEqual([false])
    expect(updates).toContainEqual(expect.objectContaining({ current: 'Proj/a.txt', currentPct: 0, loaded: 0, total: 4 }))
    expect(updates).toContainEqual(expect.objectContaining({ currentPct: 50, loaded: 1, total: 4 }))
    expect(updates).toContainEqual(expect.objectContaining({ filesDone: 2, loaded: 4 }))
    expect(updates).toContainEqual(expect.objectContaining({ note: '1 already there, left out' }))
  })

  it('tells the server when the person cancels', async () => {
    const ctrl = new AbortController()
    const api = {
      start: vi.fn().mockResolvedValue({ upload_id: 'u2', files: 3, folders_created: 0, skip: [], seconds_left: 3600 }),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      finish: vi.fn().mockResolvedValue({ files: 3, uploaded: 0, skipped: 0, failed: 0, bytes: 0 }),
      upload: vi.fn(() => {
        ctrl.abort()
        return Promise.reject(new ApiError(0, 'Upload cancelled', 'cancelled'))
      }),
    }
    await expect(runFolderUpload(7, 'sess', 'windows', folderTransfer('replace'), ctrl.signal, () => undefined, api as never)).rejects.toMatchObject({
      code: 'cancelled',
    })
    expect(api.upload).toHaveBeenCalledTimes(1)
    expect(api.finish).toHaveBeenCalledWith(7, 'sess', 'u2', true)
  })
})

describe('download as .zip', () => {
  const job = (extra: Partial<ZipJob> = {}): ZipJob => ({
    zip_id: 'z1',
    name: 'Reports.zip',
    state: 'ready',
    files: 3,
    folders: 1,
    bytes: 300,
    files_done: 0,
    bytes_done: 0,
    skipped: 0,
    error: null,
    seconds_left: 3600,
    ...extra,
  })
  const zipTransfer: Transfer = {
    id: 1,
    kind: 'download-zip',
    name: 'Reports.zip',
    folder: 'C:\\x',
    path: '',
    total: 0,
    loaded: 0,
    state: 'running',
    names: ['Reports'],
  }

  it('counts, fetches, saves, and says what was skipped', async () => {
    const saved: string[] = []
    const deps = {
      plan: vi.fn().mockResolvedValue(job()),
      poll: vi.fn().mockResolvedValue(job({ state: 'done', files_done: 3, bytes_done: 290, skipped: 1 })),
      cancel: vi.fn().mockResolvedValue(undefined),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      fetchBlob: vi.fn().mockResolvedValue(new Blob(['PK'])),
      save: vi.fn((_b: Blob, name: string) => saved.push(name)),
      browser: vi.fn(),
      pollMs: 5,
    }
    const updates: Partial<Transfer>[] = []
    await expect(
      runZipDownload(7, 'sess', zipTransfer, new AbortController().signal, (loaded, total, d) => updates.push({ loaded, total, ...d }), deps),
    ).resolves.toBe('done')
    expect(deps.plan).toHaveBeenCalledWith(7, 'sess', 'C:\\x', ['Reports'])
    expect(deps.fetchBlob).toHaveBeenCalledWith('/api/devices/7/files/sessions/sess/zips/z1/download', expect.anything())
    expect(saved).toEqual(['Reports.zip'])
    expect(deps.browser).not.toHaveBeenCalled()
    expect(updates[0]).toMatchObject({ note: 'Counting the files on the PC…' })
    expect(updates).toContainEqual(expect.objectContaining({ name: 'Reports.zip', files: 3, total: 300 }))
    expect(updates).toContainEqual(expect.objectContaining({ filesDone: 3, loaded: 290 }))
    expect(updates.at(-1)).toMatchObject({ note: '1 could not be read: see _skipped.txt in the .zip' })
  })

  it('hands a big .zip to the browser and follows it on the server', async () => {
    const states = [job({ state: 'running', bytes: 2e9, bytes_done: 1e9, files_done: 1 }), job({ state: 'done', bytes: 2e9, bytes_done: 2e9, files_done: 3 })]
    const deps = {
      plan: vi.fn().mockResolvedValue(job({ bytes: 2e9 })),
      poll: vi.fn(() => Promise.resolve(states.shift() ?? job({ state: 'done' }))),
      cancel: vi.fn().mockResolvedValue(undefined),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      fetchBlob: vi.fn(),
      save: vi.fn(),
      browser: vi.fn(),
      pollMs: 5,
    }
    await expect(runZipDownload(7, 'sess', zipTransfer, new AbortController().signal, () => undefined, deps)).resolves.toBe('done')
    expect(deps.browser).toHaveBeenCalledWith('/api/devices/7/files/sessions/sess/zips/z1/download', 'Reports.zip')
    expect(deps.fetchBlob).not.toHaveBeenCalled()
    expect(deps.poll).toHaveBeenCalledTimes(2)
  })

  it('stops the server side on cancel, and gives the server’s reason when the stream breaks', async () => {
    const ctrl = new AbortController()
    const deps = {
      plan: vi.fn().mockResolvedValue(job()),
      poll: vi.fn().mockResolvedValue(job({ state: 'running' })),
      cancel: vi.fn().mockResolvedValue(undefined),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      fetchBlob: vi.fn(() => {
        ctrl.abort()
        return Promise.reject(new ApiError(0, 'Download cancelled', 'cancelled'))
      }),
      save: vi.fn(),
      browser: vi.fn(),
      pollMs: 5,
    }
    await expect(runZipDownload(7, 'sess', zipTransfer, ctrl.signal, () => undefined, deps)).rejects.toMatchObject({ code: 'cancelled' })
    expect(deps.cancel).toHaveBeenCalledWith(7, 'sess', 'z1')
    expect(deps.save).not.toHaveBeenCalled()

    const broke = {
      ...deps,
      cancel: vi.fn().mockResolvedValue(undefined),
      poll: vi.fn().mockResolvedValue(job({ state: 'failed', error: 'The PC did not answer in time' })),
      fetchBlob: vi.fn().mockRejectedValue(new ApiError(0, 'The download stopped: the connection to Orbit was lost', 'download_failed')),
    }
    await expect(runZipDownload(7, 'sess', zipTransfer, new AbortController().signal, () => undefined, broke)).rejects.toMatchObject({
      message: 'The PC did not answer in time',
    })
    expect(broke.cancel).not.toHaveBeenCalled()

    const ended = { ...broke, poll: vi.fn().mockRejectedValue(new ApiError(410, 'This file session has ended', 'files_session_ended')) }
    await expect(runZipDownload(7, 'sess', zipTransfer, new AbortController().signal, () => undefined, ended)).rejects.toMatchObject({ status: 410 })
  })
})

describe('one transfer at a time per tunnel', () => {
  const busy = () => new ApiError(409, 'Another file transfer with this PC is still running: wait for it to finish', 'transfer_busy')

  it('waits while the tunnel is busy and runs the transfer again', async () => {
    let calls = 0
    const waits: boolean[] = []
    const fn = () => (++calls < 3 ? Promise.reject(busy()) : Promise.resolve('ok'))
    await expect(retryWhileBusy(fn, new AbortController().signal, (w) => waits.push(w), { stepsMs: [1] })).resolves.toBe('ok')
    expect(calls).toBe(3)
    expect(waits).toEqual([true, true, false])
  })

  it('gives up after the longest wait, stops on cancel, and passes other errors on', async () => {
    const always = () => Promise.reject(busy())
    await expect(retryWhileBusy(always, new AbortController().signal, undefined, { stepsMs: [1], maxMs: 5 })).rejects.toMatchObject({
      code: 'transfer_busy',
      message: 'Another file transfer with this PC kept it busy for 15 minutes: try again later',
    })
    const ctrl = new AbortController()
    const run = retryWhileBusy(always, ctrl.signal, () => ctrl.abort(), { stepsMs: [10_000] })
    await expect(run).rejects.toMatchObject({ code: 'cancelled' })
    const other = () => Promise.reject(new ApiError(409, 'refused', 'windows_refused'))
    await expect(retryWhileBusy(other, new AbortController().signal)).rejects.toMatchObject({ code: 'windows_refused' })
  })

  it('waits until the tunnel is free, and follows a download the browser saves', async () => {
    const answers = [true, true, false]
    const status = vi.fn(() => Promise.resolve({ busy: answers.shift() ?? false, seconds_left: 600 }))
    const waits: boolean[] = []
    await expect(waitUntilFree(status, new AbortController().signal, (w) => waits.push(w), { stepMs: 1 })).resolves.toMatchObject({
      busy: false,
    })
    expect(status).toHaveBeenCalledTimes(3)
    expect(waits).toEqual([true, true, false])

    // The browser's request takes the tunnel, then gives it back: the slot is kept until then.
    const seen = [false, true, true, false]
    const follow = vi.fn(() => Promise.resolve({ busy: seen.shift() ?? false, seconds_left: 600 }))
    await followBrowserDownload(follow, new AbortController().signal, { stepMs: 1, startMs: 10_000 })
    expect(follow).toHaveBeenCalledTimes(4)
    // Never busy (a tiny file, or the browser was quick): it stops after startMs.
    const never = vi.fn(() => Promise.resolve({ busy: false, seconds_left: 600 }))
    await followBrowserDownload(never, new AbortController().signal, { stepMs: 1, startMs: 5 })
    // Cancel stops waiting without an error (the browser keeps its download).
    const ctrl = new AbortController()
    const stuck = vi.fn(() => Promise.resolve({ busy: true, seconds_left: 600 }))
    const run = followBrowserDownload(stuck, ctrl.signal, { stepMs: 5 })
    setTimeout(() => ctrl.abort(), 20)
    await expect(run).resolves.toBeUndefined()
  })

  it('warns when the session may end before a big transfer', () => {
    expect(timeWarning(50_000_000, 3600)).toBeNull()
    expect(timeWarning(2_000_000_000, 600)).toBe(
      'Only about 10 min left in this file session, and this may need longer. To be safe, cancel, end the session, reconnect and start again.',
    )
    expect(timeWarning(2_000_000_000, 20)).toMatch(/^Only about 1 min left/)
  })

  const tree = buildUploadTree(['F/a.txt', 'F/b.txt'].map((p) => ({ path: p, file: file(p.split('/').pop()!, 2) })))
  const transfer: Transfer = { id: 1, kind: 'upload-folder', name: 'F', folder: 'C:\\x', path: '', total: 4, loaded: 0, state: 'running', tree, choice: 'skip' }

  it('a folder upload waits for a busy tunnel instead of failing its files', async () => {
    let tries = 0
    const api = {
      start: vi.fn().mockResolvedValue({ upload_id: 'u3', files: 2, folders_created: 1, skip: [], seconds_left: 3600 }),
      finish: vi.fn().mockResolvedValue({ files: 2, uploaded: 2, skipped: 0, failed: 0, bytes: 4 }),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      upload: vi.fn((_d: number, _s: string, _f: string, _b: Blob, o: { name?: string } = {}) =>
        o.name === 'a.txt' && ++tries < 3 ? Promise.reject(busy()) : Promise.resolve(e(o.name ?? '')),
      ),
      busySteps: [1],
    }
    const notes: (string | undefined)[] = []
    await expect(
      runFolderUpload(7, 'sess', 'windows', transfer, new AbortController().signal, (_l, _t, d) => notes.push(d?.note), api as never),
    ).resolves.toBe('done')
    expect(api.upload).toHaveBeenCalledTimes(4) // a.txt three times (busy, busy, ok), b.txt once
    expect(notes).toContain(WAITING_NOTE)
    expect(api.finish).toHaveBeenCalledWith(7, 'sess', 'u3', false)
  })

  it('a folder upload stops after too many failures in a row', async () => {
    const many = buildUploadTree(
      Array.from({ length: MAX_FAILS_IN_A_ROW + 5 }, (_, i) => ({ path: `F/${String(i).padStart(2, '0')}.txt`, file: file('x', 1) })),
    )
    const api = {
      start: vi.fn().mockResolvedValue({ upload_id: 'u4', files: many.files.length, folders_created: 0, skip: [], seconds_left: 3600 }),
      finish: vi.fn().mockResolvedValue({ files: 15, uploaded: 0, skipped: 0, failed: 10, bytes: 0 }),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      upload: vi.fn(() => Promise.reject(new ApiError(409, 'Windows did not let Orbit write this file', 'windows_refused'))),
    }
    await expect(
      runFolderUpload(7, 'sess', 'windows', { ...transfer, tree: many }, new AbortController().signal, () => undefined, api as never),
    ).rejects.toMatchObject({
      code: 'too_many_failures',
      message: expect.stringMatching(/^The upload stopped: 10 files in a row failed \(last: F\/09\.txt \(Windows did not let Orbit write this file\)\)\. 0 of 15 files went up before\.$/),
    })
    expect(api.upload).toHaveBeenCalledTimes(MAX_FAILS_IN_A_ROW)
    expect(api.finish).toHaveBeenCalledWith(7, 'sess', 'u4', false)
  })

  it('a .zip waits for a busy tunnel, and a big one starts in the browser only when the tunnel is free', async () => {
    const job: ZipJob = {
      zip_id: 'z9',
      name: 'Reports.zip',
      state: 'ready',
      files: 1,
      folders: 0,
      bytes: 10,
      files_done: 0,
      bytes_done: 0,
      skipped: 0,
      error: null,
      seconds_left: 3600,
    }
    let fetches = 0
    const deps = {
      plan: vi.fn().mockResolvedValue(job),
      poll: vi.fn().mockResolvedValue({ ...job, state: 'done', files_done: 1, bytes_done: 10 }),
      cancel: vi.fn().mockResolvedValue(undefined),
      status: vi.fn().mockResolvedValue({ busy: false, seconds_left: 3600 }),
      fetchBlob: vi.fn(() => (++fetches < 2 ? Promise.reject(busy()) : Promise.resolve(new Blob(['PK'])))),
      save: vi.fn(),
      browser: vi.fn(),
      pollMs: 5,
    }
    const t: Transfer = { id: 2, kind: 'download-zip', name: 'Reports.zip', folder: 'C:\\x', path: '', total: 0, loaded: 0, state: 'running', names: ['Reports'] }
    const realSet = globalThis.setTimeout
    // retryWhileBusy's first step is 1 s: run timers at once for this test.
    vi.stubGlobal('setTimeout', ((fn: () => void) => realSet(fn, 0)) as typeof setTimeout)
    try {
      await expect(runZipDownload(7, 'sess', t, new AbortController().signal, () => undefined, deps)).resolves.toBe('done')
    } finally {
      vi.unstubAllGlobals()
    }
    expect(deps.fetchBlob).toHaveBeenCalledTimes(2)
    expect(deps.save).toHaveBeenCalledTimes(1)

    const order: string[] = []
    const answers = [true, false]
    const big = {
      ...deps,
      plan: vi.fn().mockResolvedValue({ ...job, bytes: 2e9, seconds_left: 300 }),
      poll: vi.fn().mockResolvedValue({ ...job, bytes: 2e9, state: 'done' }),
      status: vi.fn(() => {
        order.push('status')
        return Promise.resolve({ busy: answers.shift() ?? false, seconds_left: 300 })
      }),
      browser: vi.fn(() => order.push('browser')),
    }
    const updates: Partial<Transfer>[] = []
    const realSet2 = globalThis.setTimeout
    vi.stubGlobal('setTimeout', ((fn: () => void) => realSet2(fn, 0)) as typeof setTimeout)
    try {
      await expect(runZipDownload(7, 'sess', t, new AbortController().signal, (_l, _t, d) => updates.push({ ...d }), big)).resolves.toBe('done')
    } finally {
      vi.unstubAllGlobals()
    }
    expect(order).toEqual(['status', 'status', 'browser'])
    expect(updates).toContainEqual(expect.objectContaining({ note: WAITING_NOTE }))
    expect(updates).toContainEqual(expect.objectContaining({ warning: expect.stringMatching(/^Only about 5 min left/) }))
  })
})
