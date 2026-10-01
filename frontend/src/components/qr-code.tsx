// A QR code as an SVG (lib/qr.ts; the bundled `qrcode` package encodes, nothing is loaded from the internet).
// Dark-blue modules on a white quiet zone in both themes, so a phone camera reads it on any screen.
import { useMemo } from 'react'
import { qrPath } from '@/lib/qr'
import { cn } from '@/lib/utils'

export function QrCode({ value, label, className }: { value: string; label: string; className?: string }) {
  const { d, size } = useMemo(() => qrPath(value), [value])
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${size} ${size}`}
      shapeRendering="crispEdges"
      className={cn('size-44 shrink-0 rounded-md border border-border', className)}
    >
      <rect width={size} height={size} className="fill-white" />
      <path d={d} className="fill-primary-hover" />
    </svg>
  )
}
