// The Map tab (request 129): types for GET /map and the diagram's layout, worked out here (pure functions, tested)
// so the page only draws. Office network → branches (columns) → rooms (cards) → devices (tiles).

export type MapOnline = 'online' | 'offline' | 'unknown'

export interface MapDevice {
  id: number
  name: string
  hostname: string
  type: string
  online: MapOnline
  monitoring_missing: boolean
  rdp_only: boolean
  user_name: string | null
  ip: string | null
}

export interface MapRoom {
  id: number
  name: string
  code: string
  kind: string
  devices: MapDevice[]
}

export interface MapBranch {
  id: number
  name: string
  code: string
  is_head_office: boolean
  rooms: MapRoom[]
}

export interface MapData {
  as_of: string
  branches: MapBranch[]
  unplaced: MapDevice[]
}

/** The state a tile shows: its own shape, colour and words (never colour alone). */
export type TileState = 'online' | 'missing' | 'offline' | 'unknown'

export function tileState(d: Pick<MapDevice, 'online' | 'monitoring_missing'>): TileState {
  if (d.online === 'online') return d.monitoring_missing ? 'missing' : 'online'
  return d.online
}

export const TILE_STATE_LABEL: Record<TileState, string> = {
  online: 'Online',
  missing: 'Online, monitoring agent missing',
  offline: 'Offline',
  unknown: 'Unknown',
}

export const isProblem = (d: MapDevice) => tileState(d) !== 'online'

// ---- Layout (px in the SVG's own coordinates) ----

export const L = {
  pad: 24,
  colW: 300,
  gapX: 28,
  rootH: 56,
  rootW: 260,
  branchH: 64,
  roomIndent: 22,
  roomHeadH: 42,
  roomPad: 12,
  roomGap: 16,
  tileH: 30,
  tileGap: 6,
  tileCols: 2,
} as const

export interface TileBox {
  d: MapDevice
  x: number
  y: number
  w: number
}

export interface RoomBox {
  key: string
  name: string
  code: string
  x: number
  y: number
  w: number
  h: number
  tiles: TileBox[]
  online: number
  offline: number
  total: number
}

export interface ColumnBox {
  key: string
  title: string
  code: string
  headOffice: boolean
  /** "No room yet": approved devices without a room. */
  unplaced: boolean
  x: number
  y: number
  rooms: RoomBox[]
  online: number
  total: number
  bottom: number
}

export interface MapLayout {
  width: number
  height: number
  root: { x: number; y: number; w: number; h: number; online: number; total: number }
  busY: number
  columns: ColumnBox[]
}

function roomBox(key: string, name: string, code: string, devices: MapDevice[], x: number, y: number, w: number): RoomBox {
  const tileW = (w - L.roomPad * 2 - (L.tileCols - 1) * L.tileGap) / L.tileCols
  const tiles = devices.map((d, i) => ({
    d,
    x: x + L.roomPad + (i % L.tileCols) * (tileW + L.tileGap),
    y: y + L.roomHeadH + Math.floor(i / L.tileCols) * (L.tileH + L.tileGap),
    w: tileW,
  }))
  const rows = Math.ceil(devices.length / L.tileCols)
  const body = rows === 0 ? 24 : rows * (L.tileH + L.tileGap) - L.tileGap
  return {
    key,
    name,
    code,
    x,
    y,
    w,
    h: L.roomHeadH + body + L.roomPad,
    tiles,
    online: devices.filter((d) => d.online === 'online').length,
    offline: devices.filter((d) => d.online === 'offline').length,
    total: devices.length,
  }
}

/** Where everything goes. Branches keep the server's order (head office first); "No room yet" comes last. */
export function layoutMap(data: MapData): MapLayout {
  const cols: { key: string; title: string; code: string; headOffice: boolean; unplaced: boolean; rooms: { key: string; name: string; code: string; devices: MapDevice[] }[] }[] =
    data.branches.map((b) => ({
      key: `b${b.id}`,
      title: b.name,
      code: b.code,
      headOffice: b.is_head_office,
      unplaced: false,
      rooms: b.rooms.map((r) => ({ key: `r${r.id}`, name: r.name, code: r.code, devices: r.devices })),
    }))
  if (data.unplaced.length) {
    cols.push({ key: 'unplaced', title: 'No room yet', code: '', headOffice: false, unplaced: true, rooms: [{ key: 'unplaced-room', name: 'Not placed', code: '', devices: data.unplaced }] })
  }
  const n = Math.max(1, cols.length)
  const width = L.pad * 2 + n * L.colW + (n - 1) * L.gapX
  const rootY = L.pad
  const busY = rootY + L.rootH + 22
  const branchY = busY + 22
  const columns: ColumnBox[] = cols.map((c, i) => {
    const x = L.pad + i * (L.colW + L.gapX)
    let y = branchY + L.branchH + 20
    const rooms = c.rooms.map((r) => {
      const box = roomBox(r.key, r.name, r.code, r.devices, x + L.roomIndent, y, L.colW - L.roomIndent)
      y += box.h + L.roomGap
      return box
    })
    return {
      key: c.key,
      title: c.title,
      code: c.code,
      headOffice: c.headOffice,
      unplaced: c.unplaced,
      x,
      y: branchY,
      rooms,
      online: rooms.reduce((s, r) => s + r.online, 0),
      total: rooms.reduce((s, r) => s + r.total, 0),
      bottom: rooms.length ? y - L.roomGap : branchY + L.branchH,
    }
  })
  const height = Math.max(...columns.map((c) => c.bottom), branchY + L.branchH) + L.pad
  const all = columns.filter((c) => !c.unplaced)
  return {
    width,
    height,
    root: {
      x: width / 2 - L.rootW / 2,
      y: rootY,
      w: L.rootW,
      h: L.rootH,
      online: all.reduce((s, c) => s + c.online, 0) + (data.unplaced.filter((d) => d.online === 'online').length),
      total: all.reduce((s, c) => s + c.total, 0) + data.unplaced.length,
    },
    busY,
    columns,
  }
}

/** A name cut to fit a tile (about 6.6 px a character at 12 px). */
export function fitText(text: string, px: number): string {
  const max = Math.max(3, Math.floor(px / 6.6))
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`
}

/** Search: name, Windows name, user or IP contains the text (case-insensitive). Empty: everything matches. */
export function matches(d: MapDevice, q: string): boolean {
  const s = q.trim().toLowerCase()
  if (!s) return true
  return [d.name, d.hostname, d.user_name ?? '', d.ip ?? ''].some((v) => v.toLowerCase().includes(s))
}
