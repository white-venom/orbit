// Security building blocks shared by the Security page and the device detail page.
import { ShieldCheck } from 'lucide-react'
import { riskStatus } from '@/lib/security'
import type { RiskSeverity, RiskyPort, SecurityIssue } from '@/lib/types'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'

export function SeverityBadge({ severity }: { severity: RiskSeverity }) {
  return <StatusBadge status={riskStatus[severity]} />
}

/** Severity badge for a risky open port; the tooltip explains why and how to fix it. */
export function RiskBadge({ risk }: { risk: RiskyPort }) {
  return (
    <Tooltip
      content={
        <span className="flex flex-col gap-1">
          <span className="font-medium">{risk.name}</span>
          <span>{risk.reason}</span>
          <span className="text-muted">Fix: {risk.fix}</span>
        </span>
      }
    >
      <span tabIndex={0} className="inline-flex items-center gap-2 rounded-sm">
        <StatusBadge status={riskStatus[risk.severity]} />
        <span className="text-muted">{risk.name}</span>
      </span>
    </Tooltip>
  )
}

/** Compact list of a device's security issues, most severe first. */
export function SecurityIssueList({ issues }: { issues: SecurityIssue[] }) {
  if (issues.length === 0)
    return (
      <p className="flex items-center gap-2 text-sm text-muted">
        <ShieldCheck className="size-4 text-ok" aria-hidden />
        No issues found
      </p>
    )
  return (
    <ul className="flex flex-col divide-y divide-border">
      {issues.map((i) => (
        <li key={`${i.kind}-${i.port ?? ''}-${i.title}`} className="flex flex-col gap-1 py-2 first:pt-0 last:pb-0">
          <span className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={i.severity} />
            <span className="text-sm font-medium text-text">{i.title}</span>
          </span>
          <span className="text-xs text-subtle">{i.detail}</span>
        </li>
      ))}
    </ul>
  )
}
