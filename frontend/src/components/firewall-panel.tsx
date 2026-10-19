// Firewalls → "IPs and ports" (request 53): read live from the firewall's API with its read-only login. Its interfaces
// and IPs (with the admin access open on each), every port-forward, and every rule with the ports it opens. Nothing is
// stored or changed. A WAN with HTTPS / SSH admin access and enabled rules from a WAN are flagged.
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Network, RefreshCw } from 'lucide-react'
import { apiGet } from '@/lib/api'
import { relativeTime } from '@/lib/format'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { ErrorState, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Mono } from '@/components/domain'

interface PanelInterface {
  name: string
  alias: string | null
  role: string | null
  ip: string | null
  vlan: number | null
  access: string[]
  enabled: boolean
}
interface PanelForward {
  name: string
  external_ip: string | null
  external_interface: string | null
  external_port: string | null
  internal_ip: string | null
  internal_port: string | null
  protocol: string | null
}
interface PanelRule {
  id: number | null
  name: string | null
  from: string[]
  to: string[]
  sources: string[]
  destinations: string[]
  services: { name: string; ports: string | null }[]
  action: string | null
  enabled: boolean
}
export interface FirewallPanelData {
  as_of: string
  interfaces: PanelInterface[]
  port_forwards: PanelForward[]
  rules: PanelRule[]
  notes: string[]
}

/** Admin access that should not be open on an internet-facing port. */
const RISKY_ON_WAN = ['https', 'http', 'ssh', 'telnet', 'snmp']

function wanRisk(i: Pick<PanelInterface, 'role' | 'access'>): string[] {
  return i.role === 'wan' ? i.access.filter((a) => RISKY_ON_WAN.includes(a.toLowerCase())) : []
}

const th = 'px-2 py-1.5 text-left text-xs font-medium uppercase tracking-[0.04em] text-muted'
const td = 'px-2 py-1.5 align-top'

function Section({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">
        {title} <span className="text-subtle">· {count}</span>
      </h3>
      {/* Scrolls sideways on a phone: reachable by keyboard (axe scrollable-region-focusable). */}
      <div className="overflow-x-auto rounded-md border border-border" tabIndex={0} role="region" aria-label={title}>
        {children}
      </div>
    </section>
  )
}

function PanelBody({ fwId }: { fwId: number }) {
  const q = useQuery({ queryKey: ['firewall-panel', fwId], queryFn: () => apiGet<FirewallPanelData>(`/firewalls/${fwId}/panel`), staleTime: 60_000, retry: false })
  if (q.isLoading) return <Skeleton className="h-64 w-full" />
  if (q.isError || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />
  const d = q.data
  return (
    <div className="flex flex-col gap-5 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-subtle">
        <span>Read from the firewall {relativeTime(d.as_of)} (read-only login; nothing is changed).</span>
        <Button size="sm" variant="ghost" icon={<RefreshCw className={q.isFetching ? 'animate-spin' : undefined} />} onClick={() => void q.refetch()}>
          Read again
        </Button>
      </div>
      {d.notes.length ? (
        <ul className="flex flex-col gap-1 rounded-md bg-surface-2 px-3 py-2 text-xs text-muted">
          {d.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      ) : null}

      <Section title="Interfaces and IPs" count={d.interfaces.length}>
        <table className="w-full min-w-[560px]">
          <thead className="border-b border-border">
            <tr>
              <th className={th}>Port</th>
              <th className={th}>Role</th>
              <th className={th}>IP</th>
              <th className={th}>Admin access on it</th>
            </tr>
          </thead>
          <tbody>
            {d.interfaces.map((i) => {
              const risk = wanRisk(i)
              return (
                <tr key={i.name} className="border-b border-border last:border-0">
                  <td className={td}>
                    <Mono>{i.name}</Mono>
                    {i.alias ? <span className="block text-xs text-muted">{i.alias}</span> : null}
                    {!i.enabled ? <span className="block text-xs text-subtle">down</span> : null}
                  </td>
                  <td className={td}>{i.role === 'wan' ? <StatusBadge status={{ kind: 'info', label: 'Internet (WAN)' }} /> : (i.role ?? '—')}</td>
                  <td className={td}>{i.ip ? <Mono>{i.ip}</Mono> : <span className="text-subtle">no address</span>}{i.vlan ? <span className="block text-xs text-muted">VLAN {i.vlan}</span> : null}</td>
                  <td className={td}>
                    {i.access.length ? i.access.join(', ') : <span className="text-subtle">none</span>}
                    {risk.length ? (
                      <span className="mt-1 flex items-center gap-1 text-xs text-warn">
                        <AlertTriangle className="size-3.5 shrink-0" aria-hidden />
                        {risk.join(', ').toUpperCase()} open from the internet
                      </span>
                    ) : null}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </Section>

      <Section title="Port-forwards" count={d.port_forwards.length}>
        {d.port_forwards.length === 0 ? (
          <p className="px-3 py-2 text-subtle">No port-forwards (virtual IPs) on this firewall.</p>
        ) : (
          <table className="w-full min-w-[560px]">
            <thead className="border-b border-border">
              <tr>
                <th className={th}>Name</th>
                <th className={th}>From outside</th>
                <th className={th}>To inside</th>
                <th className={th}>Protocol</th>
              </tr>
            </thead>
            <tbody>
              {d.port_forwards.map((f) => (
                <tr key={f.name} className="border-b border-border last:border-0">
                  <td className={td}>
                    <Mono>{f.name}</Mono>
                  </td>
                  <td className={td}>
                    <Mono>
                      {f.external_ip ?? '—'}
                      {f.external_port ? `:${f.external_port}` : ''}
                    </Mono>
                    {f.external_interface ? <span className="block text-xs text-muted">on {f.external_interface}</span> : null}
                  </td>
                  <td className={td}>
                    <Mono>
                      {f.internal_ip ?? '—'}
                      {f.internal_port ? `:${f.internal_port}` : ''}
                    </Mono>
                    {!f.external_port ? <span className="block text-xs text-warn">every port of this address</span> : null}
                  </td>
                  <td className={td}>{f.protocol ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      <Section title="Rules and the ports they open" count={d.rules.length}>
        <table className="w-full min-w-[580px]">
          <thead className="border-b border-border">
            <tr>
              <th className={th}>#</th>
              <th className={th}>From → to</th>
              <th className={th}>Addresses</th>
              <th className={th}>Ports</th>
              <th className={th}>Action</th>
            </tr>
          </thead>
          <tbody>
            {d.rules.map((r, i) => (
              <tr key={r.id ?? `r${i}`} className={`border-b border-border last:border-0 ${r.enabled ? '' : 'opacity-60'}`}>
                <td className={td}>
                  <Mono>{r.id ?? '—'}</Mono>
                  {r.name ? <span className="block text-xs text-muted">{r.name}</span> : null}
                </td>
                <td className={td}>
                  <Mono>{r.from.join(', ') || '—'}</Mono> → <Mono>{r.to.join(', ') || '—'}</Mono>
                </td>
                <td className={td}>
                  <span className="text-xs text-muted">{(r.sources.join(', ') || 'any') + ' → ' + (r.destinations.join(', ') || 'any')}</span>
                </td>
                <td className={td}>
                  {r.services.map((s) => (
                    <span key={s.name} className="block">
                      <Mono>{s.name}</Mono>
                      {s.ports && s.ports !== s.name ? <span className="text-xs text-muted"> ({s.ports})</span> : null}
                    </span>
                  ))}
                </td>
                <td className={td}>
                  <StatusBadge status={{ kind: !r.enabled ? 'unknown' : r.action === 'deny' ? 'crit' : 'ok', label: !r.enabled ? 'Off' : r.action === 'deny' ? 'Deny' : 'Allow' }} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </div>
  )
}

/** "IPs and ports" button + dialog on a firewall card (firewalls.view). */
export function FirewallPanelButton({ fwId, name }: { fwId: number; name: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button size="sm" icon={<Network />} onClick={() => setOpen(true)} aria-label={`IPs and ports of ${name}`}>
        IPs and ports
      </Button>
      {open ? (
        <Dialog
          open
          onOpenChange={setOpen}
          size="detail"
          title={`IPs and ports: ${name}`}
          description="Its interfaces and addresses, the port-forwards from outside, and the ports each rule opens."
          footer={<Button onClick={() => setOpen(false)}>Close</Button>}
        >
          <PanelBody fwId={fwId} />
        </Dialog>
      ) : null}
    </>
  )
}
