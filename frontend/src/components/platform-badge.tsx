import { platformLabel, platformOf, type AgentPlatform } from '@/lib/agent-updates'
import { StatusBadge } from '@/components/ui/status'

/** Windows / Linux: which devices a version, release or rollout is for. */
export function PlatformBadge({ platform }: { platform?: AgentPlatform | null }) {
  return <StatusBadge status={{ kind: 'unknown', label: platformLabel[platformOf({ platform })] }} />
}
