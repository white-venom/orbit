import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertOctagon, AlertTriangle } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail, IdentityAction, IdentityClaim } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { KeyValue } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'
import { cn } from '@/lib/utils'

/** Long MeshCentral node ids: the start is enough to tell two apart. */
function shortNode(id: string | null): string {
  if (!id) return 'none'
  return id.length > 22 ? `${id.slice(0, 20)}…` : id
}

function seen(ts: string | null) {
  if (!ts) return 'Never'
  return (
    <Tooltip content={absoluteTime(ts)}>
      <span>{relativeTime(ts)}</span>
    </Tooltip>
  )
}

const OS_LABEL: Record<string, string> = { windows: 'Windows', linux: 'Linux' }
const osLabel = (f: string | null | undefined) => (f ? (OS_LABEL[f] ?? f) : 'not known')

const CONFIRM: Record<IdentityAction, { label: string; title: (d: string, c: IdentityClaim) => string; body: string }> = {
  keep: {
    label: 'Keep current',
    title: (d, c) =>
      c.kind === 'zabbix_host'
        ? `Ignore ${c.host_name ?? 'the other agent'} for ${d}?`
        : c.kind === 'os_family'
          ? `Keep ${d} as ${osLabel(c.current_os_family)}?`
          : `Keep the current remote control link of ${d}?`,
    body: 'Orbit keeps using what it has now and never alerts about this again. Choose this when the other agent is not this device (a copied identity) or the report is not true.',
  },
  accept_os: {
    label: 'Accept the new OS',
    title: (d, c) => `Treat ${d} as ${osLabel(c.os_family)} from now on?`,
    body: 'Orbit then applies the rules of that OS to this device: a Linux device gets no Windows restrictions, Windows agent updates or screenshots. Choose this only when the device really was reinstalled with that OS.',
  },
  move: {
    label: 'Use the new agent',
    title: (d, c) => `Link ${d} to ${c.host_name ?? 'the new agent'}?`,
    body: 'Orbit then takes its IPs, agent version and remote control link from the new agent. Choose this only for a real rename or reinstall of this device, never for an agent you don’t know.',
  },
  split: {
    label: 'These are 2 different PCs',
    title: (d) => `Make the other PC named ${d} its own device?`,
    body: 'Two PCs have the same Windows name. This device keeps all of its data; the other PC appears under Pending as a new device, to approve and place like any new PC. Their monitoring data stays apart once PC Helper gives each PC its own Zabbix name (with the next PC Helper update); until then the new device shows no live data.',
  },
  accept_mesh: {
    label: 'Accept new link',
    title: (d) => `Use the new remote control link for ${d}?`,
    body: 'Remote control of this device then goes to the new MeshCentral agent. Choose this only when MeshCentral was reinstalled on this device.',
  },
}

/**
 * Shown on the device page, below the pinned header and above every tab, when another agent claims to be this
 * device (security review D1). Nothing from the other agent is used until someone with "manage devices" decides;
 * the decision asks "confirm it's you".
 */
export function DeviceIdentityAlert({ d }: { d: Pick<DeviceDetail, 'id' | 'hostname' | 'identity_claims' | 'view_only'> }) {
  const claims = d.identity_claims ?? []
  if (claims.length === 0) return null
  return (
    <div className="mt-4 flex flex-col gap-2">
      {claims.map((c) => (
        <ClaimCard key={c.id} d={d} claim={c} />
      ))}
    </div>
  )
}

function ClaimCard({ d, claim }: { d: Pick<DeviceDetail, 'id' | 'hostname' | 'view_only'>; claim: IdentityClaim }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const [asking, setAsking] = useState<IdentityAction | null>(null)
  const canDecide = can('devices.manage') && !d.view_only
  const critical = claim.severity === 'critical'
  const decide = useMutation({
    mutationFn: (action: IdentityAction) => api.resolveIdentity(d.id, { action, claim_id: claim.id }),
    onSuccess: (detail) => {
      qc.setQueryData(['device', d.id], detail)
      void qc.invalidateQueries({ queryKey: ['devices'] })
      toast.success(`Saved your decision for ${d.hostname}`)
      setAsking(null)
    },
    onError: (e) => {
      setAsking(null)
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not save the decision')
    },
  })

  const headingId = `identity-claim-${claim.id}`
  const isOs = claim.kind === 'os_family'
  const title =
    claim.kind === 'zabbix_host'
      ? `Two agents claim to be ${d.hostname}`
      : isOs
        ? `${d.hostname} reports another operating system`
        : `The remote control link of ${d.hostname} changed`
  const explain =
    claim.kind === 'zabbix_host'
      ? 'Another agent reports this device’s identity (serial / UUID). Orbit keeps using the current one and takes nothing from the other until you decide.'
      : isOs
        ? `The agent now says this device runs ${osLabel(claim.os_family)}, and nothing else confirms it. Orbit keeps it as ${osLabel(claim.current_os_family)}, with all its rules and restrictions, until you decide.`
        : 'The MeshCentral agent on this device reported a new id. Remote control keeps using the old link until you accept the new one.'
  const actions: IdentityAction[] =
    claim.kind === 'zabbix_host'
      ? claim.second_pc
        ? ['keep', 'split', 'move'] // request 122: a second PC with the same Windows name
        : ['keep', 'move']
      : isOs
        ? ['keep', 'accept_os']
        : ['keep', 'accept_mesh']

  return (
    <section
      aria-labelledby={headingId}
      className={cn(
        'rounded-md border px-3 py-3 text-sm',
        critical ? 'border-crit-dot bg-crit-soft' : 'border-warn-dot bg-warn-soft',
      )}
    >
      <div className="flex flex-wrap items-start gap-2">
        {critical ? (
          <AlertOctagon className="mt-0.5 size-4 shrink-0 text-crit" aria-hidden />
        ) : (
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id={headingId} className={cn('font-medium', critical ? 'text-crit' : 'text-warn')}>
              {title}
            </h2>
            <StatusBadge status={{ kind: critical ? 'crit' : 'warn', label: critical ? 'Critical' : 'Warning' }} />
          </div>
          <p className="mt-1 max-w-[72ch] text-text">{explain}</p>
        </div>
      </div>
      <div className="mt-3 grid grid-cols-1 gap-3 rounded-md bg-surface p-3 md:grid-cols-2">
        <div className="min-w-0">
          <p className="mb-2 text-xs font-medium uppercase tracking-[0.04em] text-muted">In use now</p>
          <KeyValue
            items={
              claim.kind === 'zabbix_host'
                ? [
                    ['Zabbix host', claim.bound_host_name ?? claim.bound_host_id ?? '—', true],
                    ['Remote control link', shortNode(claim.current_mesh_node_id), true],
                  ]
                : isOs
                  ? [['Operating system', osLabel(claim.current_os_family)]]
                  : [['Remote control link', shortNode(claim.current_mesh_node_id), true]]
            }
          />
        </div>
        <div className="min-w-0">
          <p className="mb-2 text-xs font-medium uppercase tracking-[0.04em] text-muted">
            {claim.kind === 'zabbix_host' ? 'The other agent' : isOs ? 'Reported now' : 'New link'}
          </p>
          <KeyValue
            items={
              isOs
                ? [
                    ['Operating system', osLabel(claim.os_family)],
                    ['Reported by', claim.host_name ?? '—', true],
                    ['Agent version', claim.agent_version ?? '—', true],
                    ['First seen', seen(claim.first_seen_at)],
                  ]
                : claim.kind === 'zabbix_host'
                ? [
                    ['Zabbix host', claim.host_name ?? claim.host_id ?? '—', true],
                    ['IPs', claim.ips.length ? claim.ips.map((ip) => <Mono key={ip}>{ip} </Mono>) : '—'],
                    ['Agent version', claim.agent_version ?? '—', true],
                    ['Remote control link', shortNode(claim.mesh_node_id), true],
                    ['First seen', seen(claim.first_seen_at)],
                    ['Last report', seen(claim.last_seen_at)],
                  ]
                : [
                    ['Remote control link', shortNode(claim.mesh_node_id), true],
                    ['Reported by', claim.host_name ?? '—', true],
                    ['First seen', seen(claim.first_seen_at)],
                  ]
            }
          />
        </div>
      </div>
      {canDecide ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {actions.map((a) => (
            <Button
              key={a}
              variant={a === 'keep' ? 'secondary' : a === 'split' ? 'primary' : 'danger'}
              loading={decide.isPending && decide.variables === a}
              disabled={decide.isPending}
              onClick={() => setAsking(a)}
            >
              {CONFIRM[a].label}
            </Button>
          ))}
        </div>
      ) : (
        <p className="mt-3 text-muted">Someone who can manage devices must decide.</p>
      )}
      {asking ? (
        <ConfirmDialog
          open
          onOpenChange={(v) => !v && !decide.isPending && setAsking(null)}
          title={CONFIRM[asking].title(d.hostname, claim)}
          body={CONFIRM[asking].body}
          confirmLabel={CONFIRM[asking].label}
          loading={decide.isPending}
          onConfirm={() => decide.mutate(asking)}
        />
      ) : null}
    </section>
  )
}
