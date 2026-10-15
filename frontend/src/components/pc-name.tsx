// The one way every table shows a PC's name with its user (request 103): the PC name, and the person's name under it
// in smaller muted text. People remember who sits at a PC, not DESKTOP-... names. `user` is DeviceSummary.user_name:
// the person set in the PC's details, else the Windows user signed in, else nothing (then no second line at all).
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

/** Just the muted user line (for cells that build their own name line). Nothing when the user is not known. */
export function PcUserLine({ user, className }: { user?: string | null; className?: string }) {
  const name = user?.trim()
  if (!name) return null
  return (
    <span className={cn('relative block max-w-40 truncate text-xs text-subtle sm:max-w-52', className)} title={`User: ${name}`}>
      <span className="sr-only">User: </span>
      {name}
    </span>
  )
}

/** PC name (monospace, or `children` for a custom name line) with the user's name under it. Cuts long names with
 * "…"; the full text is in the title. Fits 375 px: the block never grows wider than its cell. */
export function PcName({
  name,
  user,
  children,
  className,
}: {
  name: string
  user?: string | null
  children?: ReactNode
  className?: string
}) {
  return (
    <span className={cn('flex min-w-0 flex-col leading-tight', className)}>
      {children ?? (
        <span className="block max-w-56 truncate font-mono text-[12.5px] font-medium text-text" title={name}>
          {name}
        </span>
      )}
      <PcUserLine user={user} />
    </span>
  )
}
