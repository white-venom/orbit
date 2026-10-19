// Map (request 129): every branch, room and device as one SVG diagram. Office network → branches (columns, joined by
// connector lines) → rooms (cards with an online bar) → devices (tiles with a status shape and a type icon). Hover
// shows the details, a click opens the device; search and "Problems only" fade the rest; zoom − / Fit / +.
// Colours come from the design tokens (light and dark), status is never colour alone (shape + legend + tooltip).
import { useLayoutEffect, useMemo, useRef, useState, type ComponentType, type KeyboardEvent, type MouseEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  CircleHelp,
  List,
  MapPin,
  Monitor,
  Network,
  Printer,
  Search,
  Server,
  ServerCog,
  ShieldCheck,
  Users,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import { apiGet } from '@/lib/api'
import { deviceTypeLabel } from '@/lib/status'
import { L, fitText, isProblem, layoutMap, matches, tileState, TILE_STATE_LABEL, type MapData, type MapDevice, type TileState } from '@/lib/device-map'
import type { DeviceType } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Input } from '@/components/ui/form'

const TYPE_ICON: Record<string, ComponentType<{ x?: number; y?: number; size?: number; className?: string; 'aria-hidden'?: boolean }>> = {
  pc: Monitor,
  rdp_client: Monitor,
  shared_pc: Users,
  server: Server,
  rdp_server: ServerCog,
  firewall: ShieldCheck,
  switch: Network,
  printer: Printer,
}

const STATE_FILL: Record<TileState, string> = {
  online: 'var(--ok-dot)',
  missing: 'var(--warn-dot)',
  offline: 'var(--crit-dot)',
  unknown: 'var(--unknown-dot)',
}
const TILE_BG: Record<TileState, string> = {
  online: 'var(--surface)',
  missing: 'var(--warn-soft)',
  offline: 'var(--crit-soft)',
  unknown: 'var(--surface)',
}

/** The status shape: ● online, ▲ monitoring agent missing, ■ offline, ○ unknown (centred on cx, cy). */
function StateMark({ s, cx, cy }: { s: TileState; cx: number; cy: number }) {
  const fill = STATE_FILL[s]
  if (s === 'online') return <circle cx={cx} cy={cy} r={4.5} fill={fill} />
  if (s === 'missing') return <path d={`M${cx} ${cy - 5} L${cx + 5} ${cy + 4} L${cx - 5} ${cy + 4} Z`} fill={fill} />
  if (s === 'offline') return <rect x={cx - 4} y={cy - 4} width={8} height={8} rx={1.5} fill={fill} />
  return <circle cx={cx} cy={cy} r={4} fill="none" stroke={fill} strokeWidth={1.75} />
}

function LegendMark({ s }: { s: TileState }) {
  return (
    <svg width={14} height={14} viewBox="0 0 14 14" aria-hidden className="shrink-0">
      <StateMark s={s} cx={7} cy={7} />
    </svg>
  )
}

interface Hover {
  d: MapDevice
  left: number
  top: number
}

export function DeviceMapPage() {
  const navigate = useNavigate()
  const q = useQuery({ queryKey: ['device-map'], queryFn: () => apiGet<MapData>('/map'), refetchInterval: 60_000, staleTime: 30_000 })
  const [search, setSearch] = useState('')
  const [problemsOnly, setProblemsOnly] = useState(false)
  const [scale, setScale] = useState<number | null>(null) // null = fit to the width
  const [hover, setHover] = useState<Hover | null>(null)
  const [boxW, setBoxW] = useState(0)
  const boxRef = useRef<HTMLDivElement>(null)
  const layout = useMemo(() => (q.data ? layoutMap(q.data) : null), [q.data])

  useLayoutEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setBoxW(el.clientWidth))
    ro.observe(el)
    setBoxW(el.clientWidth)
    return () => ro.disconnect()
  }, [layout])

  const fit = layout && boxW ? Math.min(1, Math.max(0.45, (boxW - 2) / layout.width)) : 1
  const zoom = scale ?? fit
  const all = useMemo(
    () => (q.data ? [...q.data.branches.flatMap((b) => b.rooms.flatMap((r) => r.devices)), ...q.data.unplaced] : []),
    [q.data],
  )
  const found = search.trim() ? all.filter((d) => matches(d, search)).length : null
  const problems = all.filter(isProblem).length

  const show = (e: MouseEvent<SVGGElement> | { currentTarget: SVGGElement }, d: MapDevice) => {
    const box = boxRef.current
    if (!box) return
    const r = e.currentTarget.getBoundingClientRect()
    const b = box.getBoundingClientRect()
    // Centred over the tile, but never past the box's edges (the tooltip is at most 260 px wide).
    const centre = r.left - b.left + box.scrollLeft + r.width / 2
    const half = 138
    const left = Math.min(Math.max(centre, box.scrollLeft + half), box.scrollLeft + box.clientWidth - half)
    setHover({ d, left, top: r.top - b.top + box.scrollTop })
  }
  const open = (d: MapDevice) => navigate(`/devices/${d.id}`)
  const onKey = (e: KeyboardEvent<SVGGElement>, d: MapDevice) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      open(d)
    }
  }

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Map"
        description="Every branch, room and device at a glance. Hover a device for details, click it to open it."
        actions={
          <>
            <Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <Link to="/devices" className="inline-flex items-center gap-1.5 text-sm font-medium text-link hover:underline max-sm:min-h-11">
              <List className="size-4" aria-hidden />
              Show as a list
            </Link>
          </>
        }
      />
      {q.isError && !q.data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : !layout ? (
        <Card className="p-4">
          <Skeleton className="h-[420px] w-full" />
        </Card>
      ) : layout.columns.length === 0 ? (
        <Card>
          <EmptyState icon={<MapPin />} title="Nothing to draw yet">
            Add branches and rooms in Locations, then approve devices into them.
          </EmptyState>
        </Card>
      ) : (
        <Card className="overflow-hidden">
          {/* Filters in one row above the diagram, then the legend. */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border px-3 py-2.5">
            <div className="relative min-w-0 flex-1 basis-56">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input className="pl-8 max-sm:h-11" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a PC, user or IP" aria-label="Find a PC, user or IP" />
            </div>
            {found !== null ? <span className="text-sm text-muted" role="status">{found === 1 ? '1 found' : `${found} found`}</span> : null}
            <Checkbox checked={problemsOnly} onCheckedChange={setProblemsOnly} label={`Problems only (${problems})`} />
            <div className="ml-auto flex items-center gap-1" role="group" aria-label="Zoom">
              <Button size="icon-sm" variant="ghost" aria-label="Zoom out" onClick={() => setScale(Math.max(0.4, +(zoom - 0.15).toFixed(2)))}>
                <ZoomOut />
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setScale(null)} aria-pressed={scale === null}>
                Fit
              </Button>
              <Button size="icon-sm" variant="ghost" aria-label="Zoom in" onClick={() => setScale(Math.min(1.6, +(zoom + 0.15).toFixed(2)))}>
                <ZoomIn />
              </Button>
              <span className="w-11 text-right text-xs tabular-nums text-subtle">{Math.round(zoom * 100)}%</span>
            </div>
          </div>
          <ul className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-border px-3 py-2 text-xs text-muted" aria-label="Legend">
            {(['online', 'missing', 'offline', 'unknown'] as TileState[]).map((s) => (
              <li key={s} className="inline-flex items-center gap-1.5">
                <LegendMark s={s} />
                {TILE_STATE_LABEL[s]}
              </li>
            ))}
            <li className="inline-flex items-center gap-1.5">
              <svg width={22} height={12} aria-hidden className="shrink-0">
                <rect x={1} y={1} width={20} height={10} rx={3} fill="none" stroke="var(--border-strong)" strokeDasharray="3 2" />
              </svg>
              Seen only via Remote Desktop (no agent)
            </li>
          </ul>

          <div ref={boxRef} className="relative min-h-[320px] overflow-x-auto bg-bg" onScroll={() => setHover(null)}>
            <svg
              width={layout.width * zoom}
              height={layout.height * zoom}
              viewBox={`0 0 ${layout.width} ${layout.height}`}
              role="group"
              aria-label="Device map: branches, rooms and devices"
              className="block"
            >
              {/* Office network → bus → each branch. */}
              <g stroke="var(--border-strong)" strokeWidth={1.5} fill="none" aria-hidden>
                <line x1={layout.width / 2} y1={layout.root.y + layout.root.h} x2={layout.width / 2} y2={layout.busY} />
                {layout.columns.length > 1 ? (
                  <line
                    x1={layout.columns[0].x + L.colW / 2}
                    y1={layout.busY}
                    x2={layout.columns[layout.columns.length - 1].x + L.colW / 2}
                    y2={layout.busY}
                  />
                ) : null}
                {layout.columns.map((c) => (
                  <line key={c.key} x1={c.x + L.colW / 2} y1={layout.busY} x2={c.x + L.colW / 2} y2={c.y} strokeDasharray={c.unplaced ? '4 3' : undefined} />
                ))}
              </g>
              <g aria-hidden>
                <rect x={layout.root.x} y={layout.root.y} width={layout.root.w} height={layout.root.h} rx={layout.root.h / 2} fill="var(--primary)" />
                <text x={layout.width / 2} y={layout.root.y + 24} textAnchor="middle" fontSize={15} fontWeight={600} fill="#fff">
                  Office network
                </text>
                <text x={layout.width / 2} y={layout.root.y + 42} textAnchor="middle" fontSize={12} fill="#fff" opacity={0.85}>
                  {layout.root.online} of {layout.root.total} online
                </text>
              </g>

              {layout.columns.map((c) => {
                const last = c.rooms[c.rooms.length - 1]
                return (
                  <g key={c.key}>
                    {/* The branch card. */}
                    <g aria-hidden>
                      <rect
                        x={c.x}
                        y={c.y}
                        width={L.colW}
                        height={L.branchH}
                        rx={12}
                        fill={c.unplaced ? 'var(--warn-soft)' : 'var(--surface)'}
                        stroke={c.unplaced ? 'var(--warn-dot)' : 'var(--border-strong)'}
                        strokeDasharray={c.unplaced ? '4 3' : undefined}
                      />
                      <text x={c.x + 16} y={c.y + 27} fontSize={15} fontWeight={600} fill="var(--text)">
                        {fitText(c.title, L.colW - 120)}
                      </text>
                      <text x={c.x + 16} y={c.y + 46} fontSize={11.5} fill="var(--text-muted)">
                        {c.unplaced ? 'Approved, no room yet' : [c.code, c.headOffice ? 'Head office' : 'Branch', `${c.rooms.length} rooms`].filter(Boolean).join(' · ')}
                      </text>
                      <text x={c.x + L.colW - 16} y={c.y + 30} textAnchor="end" fontSize={18} fontWeight={600} fill="var(--text)" className="tabular-nums">
                        {c.online}/{c.total}
                      </text>
                      <text x={c.x + L.colW - 16} y={c.y + 46} textAnchor="end" fontSize={11} fill="var(--text-muted)">
                        online
                      </text>
                    </g>
                    {/* The spine from the branch to each room. */}
                    {last ? (
                      <g stroke="var(--border-strong)" strokeWidth={1.5} fill="none" aria-hidden>
                        <line x1={c.x + 10} y1={c.y + L.branchH} x2={c.x + 10} y2={last.y + L.roomHeadH / 2} />
                        {c.rooms.map((r) => (
                          <line key={r.key} x1={c.x + 10} y1={r.y + L.roomHeadH / 2} x2={r.x} y2={r.y + L.roomHeadH / 2} />
                        ))}
                      </g>
                    ) : null}
                    {c.rooms.map((r) => {
                      const barW = 64
                      const parts = r.total
                        ? [
                            { w: (r.online / r.total) * barW, fill: 'var(--ok-dot)' },
                            { w: (r.offline / r.total) * barW, fill: 'var(--crit-dot)' },
                            { w: ((r.total - r.online - r.offline) / r.total) * barW, fill: 'var(--unknown-dot)' },
                          ].filter((p) => p.w > 0)
                        : []
                      let bx = r.x + r.w - 12 - barW
                      return (
                        <g key={r.key}>
                          <g aria-hidden>
                            <rect x={r.x} y={r.y} width={r.w} height={r.h} rx={10} fill="var(--surface-2)" stroke="var(--border)" />
                            <text x={r.x + 12} y={r.y + 19} fontSize={13} fontWeight={600} fill="var(--text)">
                              {fitText(r.name, r.w - barW - 40)}
                            </text>
                            <text x={r.x + 12} y={r.y + 34} fontSize={11} fill="var(--text-muted)" className="tabular-nums">
                              {[r.code, r.total ? `${r.online}/${r.total} online` : 'No devices'].filter(Boolean).join(' · ')}
                            </text>
                            {parts.length ? (
                              <g>
                                {parts.map((p, i) => {
                                  const seg = <rect key={i} x={bx} y={r.y + 15} width={Math.max(2, p.w - (i < parts.length - 1 ? 2 : 0))} height={6} rx={3} fill={p.fill} />
                                  bx += p.w
                                  return seg
                                })}
                              </g>
                            ) : null}
                            {r.total === 0 ? (
                              <text x={r.x + 12} y={r.y + L.roomHeadH + 14} fontSize={11.5} fill="var(--text-subtle)">
                                Empty room
                              </text>
                            ) : null}
                          </g>
                          {r.tiles.map((t) => {
                            const s = tileState(t.d)
                            const hit = matches(t.d, search)
                            const faded = !hit || (problemsOnly && !isProblem(t.d))
                            const ring = search.trim() !== '' && hit
                            const hovered = hover?.d.id === t.d.id
                            const Icon = TYPE_ICON[t.d.type] ?? CircleHelp
                            const label = `${t.d.name}, ${deviceTypeLabel[t.d.type as DeviceType] ?? t.d.type}, ${TILE_STATE_LABEL[s]}${t.d.rdp_only ? ', seen only via Remote Desktop' : ''}`
                            return (
                              <g
                                key={t.d.id}
                                role="link"
                                tabIndex={0}
                                aria-label={label}
                                className="cursor-pointer outline-none"
                                opacity={faded ? 0.18 : 1}
                                onMouseEnter={(e) => show(e, t.d)}
                                onMouseLeave={() => setHover(null)}
                                onFocus={(e) => show(e, t.d)}
                                onBlur={() => setHover(null)}
                                onClick={() => open(t.d)}
                                onKeyDown={(e) => onKey(e, t.d)}
                              >
                                <rect
                                  x={t.x}
                                  y={t.y}
                                  width={t.w}
                                  height={L.tileH}
                                  rx={6}
                                  fill={TILE_BG[s]}
                                  stroke={hovered || ring ? 'var(--primary)' : 'var(--border)'}
                                  strokeWidth={hovered || ring ? 2 : 1}
                                  strokeDasharray={t.d.rdp_only && !hovered && !ring ? '3 2' : undefined}
                                />
                                <StateMark s={s} cx={t.x + 12} cy={t.y + L.tileH / 2} />
                                <Icon x={t.x + 22} y={t.y + 8} size={14} className="text-muted" aria-hidden />
                                <text x={t.x + 41} y={t.y + 19.5} fontSize={11.5} fill="var(--text)" fontFamily="var(--font-mono, ui-monospace, monospace)">
                                  {fitText(t.d.name, t.w - 48)}
                                </text>
                              </g>
                            )
                          })}
                        </g>
                      )
                    })}
                  </g>
                )
              })}
            </svg>

            {hover ? (
              <div
                role="tooltip"
                className="pointer-events-none absolute z-10 w-max max-w-[260px] -translate-x-1/2 -translate-y-full rounded-md border border-border bg-surface px-3 py-2 text-sm shadow-pop"
                style={{ left: hover.left, top: hover.top - 6 }}
              >
                <p className="font-medium text-text [overflow-wrap:anywhere]">{hover.d.name}</p>
                {hover.d.name !== hover.d.hostname ? <p className="font-mono text-xs text-muted">{hover.d.hostname}</p> : null}
                <p className="mt-1 flex items-center gap-1.5 text-xs text-muted">
                  <LegendMark s={tileState(hover.d)} />
                  {TILE_STATE_LABEL[tileState(hover.d)]} · {deviceTypeLabel[hover.d.type as DeviceType] ?? hover.d.type}
                </p>
                {hover.d.user_name ? <p className="text-xs text-muted">User: {hover.d.user_name}</p> : null}
                {hover.d.ip ? <p className="font-mono text-xs text-muted">{hover.d.ip}</p> : null}
                {hover.d.rdp_only ? <p className="text-xs text-subtle">Seen only via Remote Desktop (no agent)</p> : null}
              </div>
            ) : null}
          </div>
        </Card>
      )}
    </div>
  )
}
