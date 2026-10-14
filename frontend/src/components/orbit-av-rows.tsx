// T11 rows for the device page's "Software & security" card: is Orbit allowed in Windows Security, other antivirus
// programs (with where IT finds the steps), and the newest time an antivirus acted on an Orbit file (lib/orbit-av.ts).
// Plain functions that return rows for <KeyValue>, like components/pc-hardware.tsx.
import type { ReactNode } from 'react'
import type { DeviceDetail } from '@/lib/types'
import { hasPcDataTabs, pcDataMissing } from '@/lib/pc-data'
import { ORBIT_AV_GUIDE, exclusionView, latestDetectionText, needsManualAllow, otherAvText } from '@/lib/orbit-av'
import { absoluteTime, relativeTime } from '@/lib/format'
import { StatusBadge } from '@/components/ui/status'

type Row = [string, ReactNode, boolean?]

const note = (content: ReactNode) => <span className="text-xs text-subtle">{content}</span>

export function orbitAvRows(d: DeviceDetail): Row[] {
  if (!hasPcDataTabs(d)) return []
  const av = d.security.orbit_av
  if (!av) {
    const why = pcDataMissing(d)
    return [
      [
        'Orbit allowed in Windows Security',
        <span key="oa" className="text-subtle">
          {why === 'Not reported yet' ? 'Not reported yet (needs the agent with the antivirus check)' : why}
        </span>,
      ],
    ]
  }
  const rows: Row[] = []
  const v = exclusionView(av)
  rows.push([
    'Orbit allowed in Windows Security',
    <span key="oa" className="flex flex-col gap-0.5">
      <span>
        <StatusBadge status={v.status} />
      </span>
      {v.note ? note(v.note) : null}
    </span>,
  ])
  const others = otherAvText(av)
  if (others) {
    rows.push([
      'Other antivirus',
      <span key="ov" className="flex flex-col gap-0.5">
        <span className="break-words">{others}</span>
        {needsManualAllow(av) ? note(<>Allow PC Helper in it: see {ORBIT_AV_GUIDE}.</>) : null}
      </span>,
    ])
  } else if (av.exclusion.state === 'blocked') {
    rows.push(['How to fix', note(<>Steps in {ORBIT_AV_GUIDE}.</>)])
  }
  const last = latestDetectionText(av)
  if (last) {
    const d0 = av.detections[0]
    rows.push([
      'Antivirus acted on Orbit',
      <span key="ad" className="flex flex-col gap-0.5">
        <span className="flex flex-wrap items-center gap-1.5">
          <StatusBadge status={{ kind: 'warn', label: `${av.detections.length} in 30 days` }} />
          <span className="break-words">{last}</span>
        </span>
        {note(
          <>
            {d0.path ? <span className="break-all font-mono text-[12px]">{d0.path}</span> : null}
            {d0.at ? (
              <span title={absoluteTime(d0.at)}>
                {d0.path ? ' · ' : ''}
                {relativeTime(d0.at)}
              </span>
            ) : null}
          </>,
        )}
      </span>,
    ])
  }
  return rows
}
