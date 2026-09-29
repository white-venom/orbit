// Data used per network purpose, biggest first: "Trading: 38 GB · Office: 1.2 GB". The name and the amount are
// kept apart on screen and for screen readers, so "Network purpose not set" never runs into "36.7 GB".
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { formatBytes, purposeShort, type PurposeTotal } from '@/lib/data-usage'

export function PurposeSplit({ purposes, empty = null, className }: { purposes: PurposeTotal[]; empty?: ReactNode; className?: string }) {
  const parts = purposes.filter((p) => p.rx_bytes + p.tx_bytes > 0)
  if (parts.length === 0) return <>{empty}</>
  return (
    // `relative` keeps the screen-reader-only text inside a sideways-scrolling table (see overflow-list.tsx).
    <span className={cn('relative', className)}>
      {parts.map((p, i) => (
        <span key={p.purpose ?? 'other'}>
          {i > 0 ? (
            <>
              <span aria-hidden> · </span>
              <span className="sr-only">, </span>
            </>
          ) : null}
          <span className="whitespace-nowrap">
            {purposeShort(p.purpose)}: <span className="font-medium tabular-nums text-muted">{formatBytes(p.rx_bytes + p.tx_bytes)}</span>
          </span>
        </span>
      ))}
    </span>
  )
}
