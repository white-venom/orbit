import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useMedia } from '@/lib/use-media'
import { Button } from '@/components/ui/button'
import { Tooltip } from '@/components/ui/tooltip'

interface PanelOptions {
  defaultWidth: number
  min: number
  max: number
}

interface Stored {
  w?: number
  /** true/false = the user's choice; missing = automatic (depends on screen width). */
  c?: boolean
}

function read(key: string): Stored {
  try {
    const raw = localStorage.getItem(`orbit-panel:${key}`)
    return raw ? (JSON.parse(raw) as Stored) : {}
  } catch {
    return {}
  }
}

function write(key: string, v: Stored) {
  try {
    localStorage.setItem(`orbit-panel:${key}`, JSON.stringify(v))
  } catch {
    // storage unavailable (private mode): the layout still works for this visit
  }
}

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, Math.round(v)))

/** Width + collapsed state of a side panel, remembered per browser. */
export function usePanel(key: string, { defaultWidth, min, max }: PanelOptions) {
  const [state, setState] = useState<Stored>(() => read(key))
  const width = clamp(state.w ?? defaultWidth, min, max)

  const update = useCallback(
    (patch: Stored) =>
      setState((s) => {
        const next = { ...s, ...patch }
        write(key, next)
        return next
      }),
    [key],
  )

  return {
    width,
    /** The user's explicit choice, or undefined when they haven't chosen. */
    collapsedChoice: state.c,
    setWidth: (w: number) => update({ w: clamp(w, min, max) }),
    resetWidth: () => update({ w: defaultWidth }),
    setCollapsed: (c: boolean) => update({ c }),
    min,
    max,
  }
}

/**
 * Drag handle on the right edge of a panel. Mouse/touch drag, or keyboard:
 * ←/→ resize, Home/End min/max, Enter or double-click resets.
 */
export function ResizeHandle({
  width,
  min,
  max,
  onResize,
  onReset,
  label,
}: {
  width: number
  min: number
  max: number
  onResize: (w: number) => void
  onReset: () => void
  label: string
}) {
  const start = useRef<{ x: number; w: number } | null>(null)
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    if (!dragging) return
    const prevCursor = document.body.style.cursor
    const prevSelect = document.body.style.userSelect
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    return () => {
      document.body.style.cursor = prevCursor
      document.body.style.userSelect = prevSelect
    }
  }, [dragging])

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    start.current = { x: e.clientX, w: width }
    setDragging(true)
  }
  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    if (!start.current) return
    onResize(start.current.w + (e.clientX - start.current.x))
  }
  function onPointerUp(e: PointerEvent<HTMLDivElement>) {
    if (!start.current) return
    start.current = null
    setDragging(false)
    e.currentTarget.releasePointerCapture(e.pointerId)
  }
  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const step = e.shiftKey ? 48 : 16
    if (e.key === 'ArrowLeft') onResize(width - step)
    else if (e.key === 'ArrowRight') onResize(width + step)
    else if (e.key === 'Home') onResize(min)
    else if (e.key === 'End') onResize(max)
    else if (e.key === 'Enter') onReset()
    else return
    e.preventDefault()
  }

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={width}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onDoubleClick={onReset}
      onKeyDown={onKeyDown}
      className="group absolute inset-y-0 -right-1.5 z-10 flex w-3 cursor-col-resize touch-none justify-center outline-none"
    >
      <span
        className={cn(
          'h-full w-0.5 bg-transparent transition-colors duration-[120ms] group-hover:bg-border-strong group-focus-visible:bg-ring',
          dragging && 'bg-primary group-hover:bg-primary',
        )}
        aria-hidden
      />
    </div>
  )
}

/**
 * Two-column page layout with a resizable, collapsible left panel (e.g. the Branch → Room tree).
 * Below 1024 px the panel stacks above the content and can still be collapsed.
 */
export function SplitView({
  storageKey,
  panelTitle,
  panel,
  children,
  defaultWidth = 260,
  min = 200,
  max = 480,
}: {
  storageKey: string
  panelTitle: string
  panel: ReactNode
  children: ReactNode
  defaultWidth?: number
  min?: number
  max?: number
}) {
  const p = usePanel(storageKey, { defaultWidth, min, max })
  const wide = useMedia('(min-width: 1024px)')
  const collapsed = p.collapsedChoice ?? false

  const toggle = (
    <Tooltip content={collapsed ? `Show ${panelTitle.toLowerCase()}` : `Hide ${panelTitle.toLowerCase()}`}>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={collapsed ? `Show ${panelTitle.toLowerCase()}` : `Hide ${panelTitle.toLowerCase()}`}
        aria-expanded={!collapsed}
        onClick={() => p.setCollapsed(!collapsed)}
      >
        {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
      </Button>
    </Tooltip>
  )

  if (!wide) {
    return (
      <div className="flex flex-col gap-4">
        <div className="rounded-lg border border-border bg-surface">
          <div className="flex h-9 items-center justify-between border-b border-border pl-3 pr-1 text-xs font-medium uppercase tracking-[0.04em] text-muted">
            {panelTitle}
            {toggle}
          </div>
          {!collapsed ? <div className="p-2">{panel}</div> : null}
        </div>
        <div className="min-w-0">{children}</div>
      </div>
    )
  }

  return (
    <div className="flex items-start gap-4">
      {collapsed ? (
        <div className="sticky top-0 flex w-10 shrink-0 flex-col items-center gap-2 rounded-lg border border-border bg-surface py-1">
          {toggle}
          <span className="text-xs font-medium uppercase tracking-[0.04em] text-muted [writing-mode:vertical-rl]">{panelTitle}</span>
        </div>
      ) : (
        <div className="sticky top-0 shrink-0" style={{ width: p.width }}>
          <div className="rounded-lg border border-border bg-surface">
            <div className="flex h-9 items-center justify-between border-b border-border pl-3 pr-1 text-xs font-medium uppercase tracking-[0.04em] text-muted">
              {panelTitle}
              {toggle}
            </div>
            <div className="max-h-[calc(100vh-180px)] overflow-y-auto p-2">{panel}</div>
          </div>
          <ResizeHandle
            width={p.width}
            min={p.min}
            max={p.max}
            onResize={p.setWidth}
            onReset={p.resetWidth}
            label={`Resize ${panelTitle.toLowerCase()}`}
          />
        </div>
      )}
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}
