// Security building blocks shared by the Security page and the device detail page.
import { ShieldCheck } from 'lucide-react'
import { riskStatus, softwareCategoryLabel } from '@/lib/security'
import type { RiskSeverity, RiskyPort, RiskySoftware, SecurityIssue } from '@/lib/types'
import { StatusBadge } from '@/components/ui/status'
import { Popover } from '@/components/ui/popover'

export function SeverityBadge({ severity }: { severity: RiskSeverity }) {
  return <StatusBadge status={riskStatus[severity]} />
}

/** Severity badge for a risky open port; click / tap / Enter opens why it is risky and how to fix it. */
export function RiskBadge({ risk }: { risk: RiskyPort }) {
  return (
    <Popover
      title={`Port ${risk.port}: ${risk.name}`}
      trigger={
        <button type="button" className="group relative inline-flex items-center gap-2 rounded-sm text-left">
          <StatusBadge status={riskStatus[risk.severity]} />
          <span className="text-muted decoration-dotted underline-offset-2 group-hover:underline">{risk.name}</span>
          <span className="sr-only">. Why and how to fix</span>
        </button>
      }
    >
      <div className="flex flex-col gap-2 px-3 py-2 text-sm">
        <p>
          <span className="font-medium">Why it is risky: </span>
          {risk.reason}
        </p>
        <p>
          <span className="font-medium">How to fix: </span>
          {risk.fix}
        </p>
        <p className="text-xs text-subtle">
          {risk.proto.toUpperCase()} {risk.port} on {risk.address}
          {risk.process ? `, program ${risk.process}` : ''}
        </p>
      </div>
    </Popover>
  )
}

/** Severity badge for a risky installed program (remote-control tool, torrent program, game) with why / how to fix. */
export function SoftwareRiskBadge({ risk }: { risk: RiskySoftware }) {
  const category = softwareCategoryLabel[risk.category]
  return (
    <Popover
      title={`${risk.rule}: ${category.toLowerCase()}`}
      trigger={
        <button type="button" className="group relative inline-flex items-center gap-2 rounded-sm text-left">
          <StatusBadge status={riskStatus[risk.severity]} />
          <span className="text-muted decoration-dotted underline-offset-2 group-hover:underline">{category}</span>
          <span className="sr-only">. Why and how to fix</span>
        </button>
      }
    >
      <div className="flex flex-col gap-2 px-3 py-2 text-sm">
        <p>
          <span className="font-medium">Why it is risky: </span>
          {risk.reason}
        </p>
        <p>
          <span className="font-medium">How to fix: </span>
          {risk.fix}
        </p>
      </div>
    </Popover>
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
