// "Needs PC Helper X.Y or newer — this PC runs 0.2.x" on a device section whose data this PC Helper is too old to send,
// with an Update button (super admins) that rolls the newest Windows release out to just this device.
// The feature → version map is lib/helper-features.ts.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Rocket } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { canOfferHelperUpdate, firstUnmetFeature, helperNeededText, type HelperFeature } from '@/lib/helper-features'
import { isLinux } from '@/lib/status'
import { Button } from '@/components/ui/button'
import { useToast } from '@/components/ui/toast'
import type { DeviceDetail } from '@/lib/types'

export function HelperTooOld({ d, features }: { d: Pick<DeviceDetail, 'id' | 'agent_version' | 'os_name' | 'os'>; features: HelperFeature[] }) {
  const { isSuperAdmin } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const feature = isLinux(d) ? null : firstUnmetFeature(features, d.agent_version)
  // The same query (and cache) as the Agent updates page; only super admins can read it.
  const page = useQuery({ queryKey: ['agent-updates'], queryFn: api.agentUpdates, enabled: isSuperAdmin && feature !== null, staleTime: 60_000 })
  const latest = page.data?.latest_version ?? null
  const start = useMutation({
    mutationFn: async () => {
      await api.createAgentRollout({ version: latest ?? '', platform: 'windows', kind: 'update', target: 'devices', target_ids: [d.id], percent: 100 })
      // Request 116: tell the PC to check now (through MeshCentral), not at its next 15-minute run. Best effort.
      try {
        return (await api.agentCheckNow(d.id)).started
      } catch {
        return false
      }
    },
    onSuccess: (now) => {
      void qc.invalidateQueries({ queryKey: ['agent-updates'] })
      toast.success(
        now
          ? `PC Helper ${latest} is installing on this PC now (a minute or two)`
          : `PC Helper ${latest} will install on this PC at its next check (about 15 minutes)`,
      )
    },
    onError: (e) => toast.error(e instanceof ApiError || e instanceof Error ? e.message : 'Something went wrong'),
  })
  if (!feature || !d.agent_version) return null
  const offer = canOfferHelperUpdate(isSuperAdmin, d.agent_version, latest)
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-muted" role="note">
      <span className="min-w-0 flex-1">{helperNeededText(feature, d.agent_version)}</span>
      {offer ? (
        <Button size="sm" icon={<Rocket />} onClick={() => start.mutate()} loading={start.isPending} disabled={start.isSuccess} aria-label={`Update the PC Helper on this PC to ${latest}`}>
          {start.isSuccess ? 'Update started' : 'Update'}
        </Button>
      ) : null}
    </div>
  )
}
