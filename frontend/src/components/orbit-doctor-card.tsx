// "Orbit Doctor" on a Windows PC's page (request 142, PC Helper 0.7.3+): what the PC's own repair task checked and
// repaired, and what waits after a repair that did not work. From the agent's orbit.doctor item (backend
// app/orbit_doctor.py); hidden for PCs that don't report it.
import type { DeviceDetail } from '@/lib/types'
import { absoluteTime, relativeTime } from '@/lib/format'
import { doctorCheckLabel, doctorStatus } from '@/lib/orbit-doctor'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status'

function When({ ts }: { ts: string | null }) {
  if (!ts) return null
  return (
    <span className="text-xs text-subtle" title={absoluteTime(ts)}>
      {relativeTime(ts)}
    </span>
  )
}

export function OrbitDoctorCard({ d }: { d: DeviceDetail }) {
  const doc = d.orbit_doctor
  if (!doc) return null
  return (
    <Card>
      <CardHeader
        title="Orbit Doctor"
        description="PC Helper checks itself every 5 minutes on the PC and repairs what broke."
        actions={<StatusBadge status={doctorStatus(doc)} />}
      />
      <CardBody className="flex flex-col gap-3 text-sm">
        {!doc.doctor ? (
          <p className="text-muted">Orbit Doctor has not run on this PC yet (it starts 3 minutes after the PC starts).</p>
        ) : (
          <p className="text-muted">
            Last run <When ts={doc.last_run_at} />
            {doc.version ? <span className="text-subtle"> · PC Helper {doc.version}</span> : null}
          </p>
        )}
        {doc.backoff.length > 0 ? (
          <div>
            <p className="text-xs font-medium text-muted">Waiting after a repair that did not work</p>
            <ul className="mt-1 flex flex-col gap-1" aria-label="Waiting repairs">
              {doc.backoff.map((b) => (
                <li key={b.check} className="break-words">
                  <span className="font-medium text-text">{doctorCheckLabel(b.check)}</span>
                  <span className="text-muted">
                    {' '}
                    · tried {b.fails} {b.fails === 1 ? 'time' : 'times'}
                    {b.next_at ? `, next try ${relativeTime(b.next_at)}` : ''}
                  </span>
                  {b.detail ? <span className="block text-xs text-subtle">{b.detail}</span> : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {doc.remote_stuck ? (
          <p className="text-warn">Remote control runs but stays disconnected after two restarts: Orbit asks for Repair remote control.</p>
        ) : null}
        {doc.repairs.length > 0 ? (
          <div>
            <p className="text-xs font-medium text-muted">Latest repairs</p>
            <ul className="mt-1 flex flex-col gap-1" aria-label="Latest repairs">
              {doc.repairs.slice(0, 5).map((r, i) => (
                <li key={`${r.check}-${r.at ?? i}`} className="break-words">
                  <span className={r.ok ? 'text-text' : 'text-crit'}>{doctorCheckLabel(r.check)}</span>
                  {r.detail ? <span className="text-muted">: {r.detail}</span> : null} <When ts={r.at} />
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {doc.reported.length > 0 ? (
          <div>
            <p className="text-xs font-medium text-muted">Left for IT</p>
            <ul className="mt-1 flex flex-col gap-1" aria-label="Left for IT">
              {doc.reported.map((r, i) => (
                <li key={`${r.check}-${r.at ?? i}`} className="break-words">
                  <span className="text-text">{doctorCheckLabel(r.check)}</span>
                  {r.detail ? <span className="text-muted">: {r.detail}</span> : null} <When ts={r.at} />
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {doc.monitor_hung_24h ? (
          <p className={doc.monitor_hung_24h > 3 ? 'text-warn' : 'text-muted'}>
            The monitoring agent froze and Orbit Doctor restarted it {doc.monitor_hung_24h}{' '}
            {doc.monitor_hung_24h === 1 ? 'time' : 'times'} in the last 24 hours
            {doc.monitor_hung_last_at ? (
              <>
                {' '}
                (last <When ts={doc.monitor_hung_last_at} />)
              </>
            ) : null}
            .
          </p>
        ) : null}
        {doc.clock_skew_seconds != null && Math.abs(doc.clock_skew_seconds) >= 30 ? (
          <p className={Math.abs(doc.clock_skew_seconds) > 60 ? 'text-warn' : 'text-muted'}>
            The PC clock is {Math.round(Math.abs(doc.clock_skew_seconds))} s{' '}
            {doc.clock_skew_seconds > 0 ? 'behind' : 'ahead of'} the Orbit server
            {doc.clock_fixed_at ? (
              <>
                ; Orbit Doctor set it right <When ts={doc.clock_fixed_at} />
              </>
            ) : null}
            .
          </p>
        ) : null}
        {doc.wmi_hangs && doc.wmi_hangs.length > 0 ? (
          <div>
            <p className="text-xs font-medium text-muted">
              Windows (WMI) queries that did not answer in time
              {doc.wmi_hangs_24h ? ` · ${doc.wmi_hangs_24h} in the last 24 hours` : ''}
            </p>
            <ul className="mt-1 flex flex-col gap-1" aria-label="WMI queries that hung">
              {doc.wmi_hangs.map((h, i) => (
                <li key={`${h.query}-${h.at ?? i}`} className="break-words">
                  <span className="font-mono text-[12.5px] text-text">{h.query}</span>
                  <span className="text-muted">
                    {h.collector ? ` in ${h.collector}` : ''}
                    {h.seconds != null ? `, gave up after ${h.seconds} s` : ''}
                  </span>{' '}
                  <When ts={h.at} />
                </li>
              ))}
            </ul>
            <p className="mt-1 text-xs text-subtle">PC Helper skips these and keeps reporting the rest. Many in a day point to a Windows WMI problem on the PC.</p>
          </div>
        ) : null}
        {doc.error ? <p className="text-xs text-subtle">{doc.error}</p> : null}
      </CardBody>
    </Card>
  )
}
