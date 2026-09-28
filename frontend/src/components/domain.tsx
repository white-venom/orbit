// Small Orbit-specific building blocks shared by several pages.
import type { ComponentType } from 'react'
import {
  HelpCircle,
  Monitor,
  MonitorSmartphone,
  Network as NetworkIcon,
  Printer,
  Server,
  ServerCog,
  ShieldCheck,
  Unplug,
  Users,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import type { DeviceType } from '@/lib/types'
import { deviceTypeLabel, NO_AGENT_HINT, noAgentStatus } from '@/lib/status'
import { Tooltip } from '@/components/ui/tooltip'
import { StatusBadge } from '@/components/ui/status'

const typeIcon: Record<DeviceType, ComponentType<{ className?: string }>> = {
  pc: Monitor,
  server: Server,
  rdp_server: ServerCog,
  shared_pc: Users,
  rdp_client: MonitorSmartphone,
  firewall: ShieldCheck,
  switch: NetworkIcon,
  printer: Printer,
  other: HelpCircle,
  unknown: HelpCircle,
}

export function DeviceTypeIcon({ type, className }: { type: DeviceType; className?: string }) {
  const Icon = typeIcon[type]
  return (
    <Tooltip content={deviceTypeLabel[type]}>
      <span role="img" aria-label={deviceTypeLabel[type]} className="inline-flex">
        <Icon className={cn('size-4 text-subtle', className)} />
      </span>
    </Tooltip>
  )
}

/** online/total as a thin bar + numbers. Colour only shows when something is offline. */
export function UpBar({ online, total, className }: { online: number; total: number; className?: string }) {
  const pct = total > 0 ? (online / total) * 100 : 0
  const allUp = total > 0 && online === total
  return (
    <div className={cn('flex items-center gap-2', className)}>
      <div
        className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-3"
        role="meter"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={online}
        aria-label={`${online} of ${total} online`}
      >
        <div className={cn('h-full rounded-full', allUp ? 'bg-ok-dot' : 'bg-primary')} style={{ width: `${pct}%` }} />
      </div>
      <span className="w-16 shrink-0 text-right text-sm tabular-nums">
        <span className={cn(online < total ? 'font-medium text-text' : 'text-muted')}>{online}</span>
        <span className="text-subtle">/{total}</span>
      </span>
    </div>
  )
}

/**
 * Small "No agent · seen via RDP" badge for PCs known only from RDP session data. `compact` (dense tables such as
 * the Devices list): an icon-only badge with the same tooltip; the text stays for screen readers.
 */
export function NoAgentBadge({ className, compact }: { className?: string; compact?: boolean }) {
  return (
    <Tooltip content={`Orbit knows this PC only from the RDP servers' session data. ${NO_AGENT_HINT}`}>
      {compact ? (
        <span className={cn('inline-flex h-5 shrink-0 items-center rounded-sm bg-info-soft px-1 text-info', className)}>
          <Unplug className="size-3.5" aria-hidden />
          <span className="sr-only">{noAgentStatus.label}</span>
        </span>
      ) : (
        <span className="inline-flex">
          <StatusBadge status={noAgentStatus} className={className} />
        </span>
      )}
    </Tooltip>
  )
}

export function Mono({ children, className }: { children: React.ReactNode; className?: string }) {
  return <span className={cn('font-mono text-[12.5px]', className)}>{children}</span>
}
