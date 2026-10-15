// The Overview's "Orbit health" card (request 117): is Orbit itself working on every PC? Counts of the open and
// acknowledged alerts of the "Orbit health" rules (GET /alerts/health); each row opens the Alerts tab on that group.
import { Link } from 'react-router-dom'
import { ArrowRight, CheckCircle2 } from 'lucide-react'
import { HEALTH_LINK, healthRows, severityKind, useAlertHealth } from '@/lib/alerts'
import { cn } from '@/lib/utils'
import { Card, CardHeader } from '@/components/ui/card'
import { ErrorState, Skeleton } from '@/components/ui/feedback'
import type { StatusKind } from '@/lib/status'

const DOT: Record<StatusKind, string> = {
  ok: 'bg-ok-dot',
  warn: 'bg-warn-dot',
  crit: 'bg-crit-dot',
  info: 'bg-info-dot',
  unknown: 'bg-unknown-dot',
}

export function OrbitHealthCard() {
  const q = useAlertHealth()
  const d = q.data
  const rows = d ? healthRows(d.rules) : []

  return (
    <Card>
      <CardHeader
        title="Orbit health"
        description="Is Orbit itself working on every PC?"
        actions={
          d && d.total > 0 ? (
            <Link to={HEALTH_LINK} className="inline-flex items-center gap-1 text-sm font-medium text-link hover:underline max-sm:min-h-11">
              Open alerts
              <ArrowRight className="size-3.5" aria-hidden />
            </Link>
          ) : undefined
        }
      />
      {q.isError && !d ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !d ? (
        <div className="flex flex-col gap-3 p-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="w-full" />
          ))}
        </div>
      ) : (
        <>
          {d.total === 0 ? (
            <p className="flex items-center gap-2 px-4 pt-3 text-base text-muted">
              <CheckCircle2 className="size-4 shrink-0 text-ok" aria-hidden />
              Orbit works on every PC it can see.
            </p>
          ) : null}
          <ul className="py-1">
            {rows.map((r) => {
              const bad = r.count > 0
              return (
                <li key={r.rule}>
                  <Link
                    to={HEALTH_LINK}
                    className="flex items-center gap-3 px-4 py-2 transition-colors duration-[120ms] hover:bg-surface-2 max-sm:min-h-11"
                  >
                    <span className={cn('size-2 shrink-0 rounded-full', bad ? DOT[severityKind[r.severity ?? 'warning']] : 'bg-ok-dot')} aria-hidden />
                    <span className={cn('min-w-0 flex-1 text-base', !bad && 'text-muted')}>{r.label}</span>
                    <span className={cn('font-mono text-base tabular-nums', bad ? 'font-semibold' : 'text-subtle')}>
                      {r.count}
                      <span className="sr-only">{r.count === 1 ? ' PC' : ' PCs'}</span>
                    </span>
                  </Link>
                </li>
              )
            })}
          </ul>
        </>
      )}
    </Card>
  )
}
