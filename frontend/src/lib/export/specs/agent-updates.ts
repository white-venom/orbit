// Agent updates (super admins): the totals, published versions, rollouts, every device's update state and the releases.
import { api } from '@/lib/api'
import {
  agentStateStatus,
  formatSize,
  latestFor,
  locationLabel,
  notCheckingInHint,
  platformLabel,
  platformOf,
  rolloutStatus,
  STATE_ORDER,
  targetLabel,
  targetSummary,
  type AgentDevice,
  type AgentRollout,
  type AgentUpdatesPage,
  type AgentVersion,
} from '@/lib/agent-updates'
import { agentReleases, installerStatus, sourceLabel, updateStatus, type AgentRelease, type AgentReleasesPage } from '@/lib/agent-releases'
import { defineSpec,list, mono, num, section, status, text, time, yesNo } from '../fields'
import { matchesText } from '../model'

interface UpdatesData {
  page: AgentUpdatesPage
  releases: AgentReleasesPage | null
}

type Total = { label: string; value: number }

export const spec = defineSpec<UpdatesData>({
  page: 'agent-updates',
  title: 'Agent updates',
  filters: [
    { key: 'q', label: 'Find a device', type: 'text', placeholder: 'Device, branch or room' },
    {
      key: 'state',
      label: 'Device status',
      type: 'select',
      allLabel: 'All statuses',
      options: STATE_ORDER.map((s) => ({ value: s, label: agentStateStatus[s].label })),
    },
  ],
  load: async () => {
    const [page, releases] = await Promise.all([api.agentUpdates(), agentReleases().catch(() => null)])
    return { page, releases }
  },
  sections: [
    section<UpdatesData, Total>({
      key: 'totals',
      title: 'Summary',
      rows: (d) => {
        const t = d.page.totals
        return [
          { label: 'Up to date', value: t.updated },
          { label: 'Waiting or installing', value: t.pending },
          { label: 'Failed or refused', value: t.failed },
          { label: 'Not checking in', value: t.not_checking_in },
          { label: 'No update planned', value: t.no_rollout },
          { label: 'All devices', value: t.devices },
        ]
      },
      fields: [text('label', 'State', (r) => r.label, { width: 'wide' }), num('value', 'Devices', (r) => r.value)],
    }),
    section<UpdatesData, AgentVersion & { latest: boolean }>({
      key: 'versions',
      title: 'Published versions',
      rows: (d) => d.page.versions.map((v) => ({ ...v, latest: v.version === latestFor(d.page, platformOf(v)) })),
      fields: [
        mono('version', 'Version', (v) => v.version),
        text('platform', 'Platform', (v) => platformLabel[platformOf(v)], { width: 'narrow' }),
        yesNo('latest', 'Latest', (v) => v.latest, { optional: true }),
        time('published', 'Published', (v) => v.published_at),
        text('by', 'Published by', (v) => v.published_by, { optional: true }),
        text('notes', 'Notes', (v) => v.notes || null, { width: 'wide', optional: true, multiline: true }),
        text('files', 'Files', (v) => `${v.file_count} · ${formatSize(v.package_size)}`, { optional: true }),
        num('on', 'Devices on it', (v) => v.devices_on),
        yesNo('rollback', 'Rollback allowed', (v) => v.rollback_available),
      ],
      empty: 'No versions published yet.',
    }),
    section<UpdatesData, AgentRollout>({
      key: 'rollouts',
      title: 'Rollouts',
      rows: (d) => d.page.rollouts,
      fields: [
        mono('version', 'Version', (r) => r.version),
        text('platform', 'Platform', (r) => platformLabel[platformOf(r)], { width: 'narrow', optional: true }),
        text('kind', 'Kind', (r) => (r.kind === 'rollback' ? 'Rollback' : 'Update'), { width: 'narrow' }),
        text('target', 'Target', (r) => `${targetLabel[r.target]}: ${targetSummary(r)}`, { width: 'wide' }),
        text('labels', 'Target names', (r) => list(r.target_labels), { width: 'wide', optional: true }),
        text('share', 'Share', (r) => (r.target === 'devices' ? 'All picked' : `${r.percent}%`), { width: 'narrow' }),
        text('progress', 'Progress', (r) =>
          r.state === 'superseded'
            ? 'A newer rollout decides'
            : `${r.devices_updated} of ${r.devices_governed} updated${r.devices_pending ? ` (${r.devices_pending} waiting in Pending)` : ''}`,
        ),
        num('failed', 'Failed', (r) => r.devices_failed, { optional: true }),
        status('status', 'Status', (r) => rolloutStatus(r)),
        time('started', 'Started', (r) => r.created_at),
        text('by', 'Started by', (r) => r.created_by || null, { optional: true }),
      ],
      empty: 'No rollouts yet.',
    }),
    section<UpdatesData, AgentDevice>({
      key: 'devices',
      title: 'Devices',
      description: 'Every PC and server with the Orbit agent.',
      rows: (d, f) =>
        d.page.devices
          .filter((x) => (!f.state || x.state === f.state) && (!f.q || matchesText(f.q, x.hostname, x.branch_name, x.room_name)))
          .sort((a, b) => STATE_ORDER.indexOf(a.state) - STATE_ORDER.indexOf(b.state) || a.hostname.localeCompare(b.hostname, undefined, { numeric: true })),
      fields: [
        text('hostname', 'Device', (x) => x.hostname, { width: 'wide' }),
        text('where', 'Location', (x) => locationLabel(x), { width: 'wide' }),
        mono('current', 'Installed', (x) => x.current_version),
        mono('target', 'Target', (x) => x.target_version),
        status('state', 'Status', (x) => agentStateStatus[x.state]),
        text('hint', 'Note', (x) => notCheckingInHint(x), { width: 'wide', optional: true }),
        text('error', 'Error', (x) => x.error, { width: 'wide', optional: true }),
        time('check', 'Last check', (x) => x.last_check_at),
        time('report', 'Last report', (x) => x.last_report_at, { optional: true }),
      ],
      empty: 'No devices match these filters.',
    }),
    section<UpdatesData, NonNullable<AgentUpdatesPage['linux_devices']>[number]>({
      key: 'linux',
      title: 'Linux devices',
      optional: true,
      when: (d) => (d.page.linux_devices?.length ?? 0) > 0,
      rows: (d) => d.page.linux_devices ?? [],
      fields: [
        text('hostname', 'Device', (x) => x.hostname, { width: 'wide' }),
        text('where', 'Location', (x) => locationLabel(x), { width: 'wide' }),
        mono('current', 'Linux agent', (x) => x.current_version),
        mono('target', 'Target', (x) => x.target_version ?? null, { optional: true }),
        status('state', 'Status', (x) => (x.state ? agentStateStatus[x.state] : null)),
        time('seen', 'Last seen', (x) => x.last_seen_at, { optional: true }),
      ],
    }),
    section<UpdatesData, AgentRelease>({
      key: 'releases',
      title: 'Releases',
      description: 'Signed release bundles: update package and installer zip.',
      optional: true,
      when: (d) => d.releases !== null,
      rows: (d) => d.releases?.releases ?? [],
      fields: [
        mono('version', 'Version', (r) => r.version),
        text('platform', 'Platform', (r) => platformLabel[platformOf(r)], { width: 'narrow', optional: true }),
        text('source', 'Source', (r) => sourceLabel(r.source)),
        yesNo('installs', 'Used for new installs', (r) => r.used_for_new_installs),
        time('built', 'Built', (r) => r.built_at ?? r.published_at),
        text('built_by', 'Built by', (r) => r.built_by ?? r.published_by, { optional: true }),
        text('notes', 'Notes', (r) => r.notes || null, { width: 'wide', optional: true, multiline: true }),
        status('update', 'Update package', (r) => updateStatus(r)),
        status('installer', 'Installer zip', (r) => installerStatus(r)),
        text('size', 'Installer size', (r) => (r.installer ? formatSize(r.installer.size_bytes) : null), { optional: true }),
        num('on', 'Devices on it', (r) => r.devices_on),
      ],
      empty: 'No releases uploaded yet.',
    }),
  ],
})
