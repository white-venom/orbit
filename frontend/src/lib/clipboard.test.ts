import { describe, expect, it } from 'vitest'
import {
  appHint,
  bytesText,
  CLIP_MAX_DAYS,
  clipboardExcelUrl,
  clipboardQuery,
  dayBars,
  isClipKind,
  KIND_LABELS,
  KIND_ORDER,
  sizeText,
  type ClipFilters,
} from './clipboard'
import { rangeError } from './reports'

const base = { length: null, files_count: null, files_bytes: null, image_w: null, image_h: null, drive: null }
const filters: ClipFilters = { from: '2026-10-01', to: '2026-10-02', branchId: null, roomId: null, username: '', deviceId: null, kind: '' }

describe('the 92-day limit', () => {
  it('matches the server and is checked before sending', () => {
    expect(CLIP_MAX_DAYS).toBe(92)
    expect(rangeError('2026-07-01', '2026-09-30', CLIP_MAX_DAYS)).toBeNull() // 92 days
    expect(rangeError('2026-06-30', '2026-09-30', CLIP_MAX_DAYS)).toBe('Pick at most 92 days')
    expect(rangeError('2026-06-30', '2026-09-30')).toBeNull() // the other reports keep 366
  })
})

describe('bytesText', () => {
  it('uses 1024-based units', () => {
    expect(bytesText(0)).toBe('0 B')
    expect(bytesText(1023)).toBe('1023 B')
    expect(bytesText(1024)).toBe('1.0 KB')
    expect(bytesText(12.4 * 1024 * 1024)).toBe('12.4 MB')
    expect(bytesText(40 * 1024 * 1024)).toBe('40.0 MB')
    expect(bytesText(3 * 1024 ** 3)).toBe('3.0 GB')
    expect(bytesText(5000 * 1024 ** 3)).toBe('5000 GB')
  })
  it('handles missing values', () => {
    expect(bytesText(null)).toBe('—')
    expect(bytesText(-1)).toBe('—')
  })
})

describe('sizeText', () => {
  it('text', () => {
    expect(sizeText({ ...base, kind: 'text', length: 1234 })).toBe('1,234 characters')
    expect(sizeText({ ...base, kind: 'text', length: 1 })).toBe('1 character')
    expect(sizeText({ ...base, kind: 'text' })).toBe('—')
  })
  it('files', () => {
    expect(sizeText({ ...base, kind: 'files', files_count: 3, files_bytes: 12.4 * 1024 * 1024 })).toBe('3 files · 12.4 MB')
    expect(sizeText({ ...base, kind: 'files', files_count: 1 })).toBe('1 file')
  })
  it('image', () => {
    expect(sizeText({ ...base, kind: 'image', image_w: 1920, image_h: 1080 })).toBe('1920 × 1080')
    expect(sizeText({ ...base, kind: 'image' })).toBe('—')
  })
  it('usb', () => {
    expect(sizeText({ ...base, kind: 'usb', files_count: 5, files_bytes: 40 * 1024 * 1024, drive: 'E: (KINGSTON)' })).toBe(
      '5 files · 40.0 MB → E: (KINGSTON)',
    )
  })
  it('excluded, throttled, other', () => {
    expect(sizeText({ ...base, kind: 'excluded' })).toBe('Not recorded')
    expect(sizeText({ ...base, kind: 'throttled' })).toBe('Limit reached')
    expect(sizeText({ ...base, kind: 'other' })).toBe('—')
  })
  it('unsupported: why copies cannot be recorded in that session (Linux)', () => {
    expect(sizeText({ ...base, kind: 'unsupported', reason: 'wayland' })).toBe("Wayland session: copies can't be recorded")
    expect(sizeText({ ...base, kind: 'unsupported', reason: 'no_x11' })).toBe("No X11 libraries: copies can't be recorded")
    expect(sizeText({ ...base, kind: 'unsupported' })).toBe("Copies can't be recorded in this session")
    expect(KIND_LABELS.unsupported).toBe('Not supported')
    expect(KIND_ORDER.at(-1)).toBe('unsupported')
    expect(isClipKind('unsupported')).toBe(true)
  })
})

describe('query building', () => {
  it('adds device and kind only when set', () => {
    expect(clipboardQuery(filters)).toEqual({ from: '2026-10-01', to: '2026-10-02' })
    expect(clipboardQuery({ ...filters, deviceId: 7, kind: 'usb', username: ' bob ' })).toEqual({
      from: '2026-10-01',
      to: '2026-10-02',
      username: 'bob',
      device_id: 7,
      kind: 'usb',
    })
  })
  it('builds the Excel url', () => {
    expect(clipboardExcelUrl({ ...filters, deviceId: 7, kind: 'text' })).toBe(
      '/api/reports/clipboard.xlsx?from=2026-10-01&to=2026-10-02&device_id=7&kind=text',
    )
  })
})

describe('helpers', () => {
  it('knows kinds', () => {
    expect(isClipKind('usb')).toBe(true)
    expect(isClipKind('nope')).toBe(false)
    expect(isClipKind(null)).toBe(false)
  })
  it('hints for RDP apps', () => {
    expect(appHint('rdpclip')).toMatch(/connects from/)
    expect(appHint('MSTSC.exe')).toMatch(/inside a Remote Desktop session/)
    expect(appHint('excel')).toBeNull()
    expect(appHint(null)).toBeNull()
  })
  it('scales day bars to the busiest day', () => {
    expect(dayBars([{ copies: 10, usb_files: 0 }, { copies: 5, usb_files: 10 }, { copies: 0, usb_files: 0 }])).toEqual([
      { copies: 100, usb: 0 },
      { copies: 50, usb: 100 },
      { copies: 0, usb: 0 },
    ])
    expect(dayBars([{ copies: 0, usb_files: 0 }])).toEqual([{ copies: 0, usb: 0 }])
  })
})
