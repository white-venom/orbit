// RDP sessions: the RDP hosts with their load, who is connected now, and ended sessions (history).
import { api } from '@/lib/api'
import { clientPlaceText, hostKindsText, countByType, noClientText } from '@/lib/rdp-hosts'
import { matchesServesFilter } from '@/lib/serves'
import { deviceTypeLabel, onlineStatus, sessionStatus } from '@/lib/status'
import { formatShare, processItems } from '@/lib/users'
import type { RdpServer, RdpSession, SessionState } from '@/lib/types'
import { custom, defineSpec, mono, num, pct, section, status, text, time, where } from '../fields'
import { cutNote, fetchAllPages, istDayEnd, istDayStart } from '../model'
import type { ExportField } from '../types'

interface RdpData {
  servers: RdpServer[]
  live: RdpSession[]
  history: { items: RdpSession[]; total: number }
}

const STATES: SessionState[] = ['active', 'idle', 'disconnected']

function sessionFields(ended: boolean): ExportField<RdpSession>[] {
  return [
    text<RdpSession>('server', 'RDP host', (s) => s.server_name, { width: 'wide' }),
    text<RdpSession>('user', 'User', (s) => s.username),
    status<RdpSession>('state', 'State', (s) => sessionStatus[s.state]),
    text<RdpSession>('client', 'Client PC', (s) => s.client_name ?? noClientText(s), { width: 'wide' }),
    text<RdpSession>('client_user', 'Client user', (s) => s.client_user_name, { optional: true }),
    text<RdpSession>(
      'where',
      'Branch › Room',
      (s) => (s.client_branch_name ? where(s.client_branch_name, s.client_room_name ?? '(no room yet)') : clientPlaceText(s)),
      { width: 'wide' },
    ),
    text<RdpSession>(
      'apps',
      'Running apps',
      (s) => {
        const names = processItems(s.processes).map((p) => p.label)
        return names.length ? [...new Set(names)].join(', ') : null
      },
      { width: 'wide', optional: ended },
    ),
    mono<RdpSession>('ip', 'Client IP', (s) => s.client_ip),
    time<RdpSession>('logon', ended ? 'Connected' : 'Connected since', (s) => s.logon_at),
    ...(ended ? [time<RdpSession>('ended', 'Ended', (s) => s.ended_at)] : []),
    custom<RdpSession>(
      'idle',
      'Idle for',
      (s) => (s.idle_seconds != null && !ended ? `${Math.round(s.idle_seconds / 60)} min` : null),
      { optional: true, align: 'right', width: 'narrow' },
    ),
  ]
}

export const spec = defineSpec<RdpData>({
  page: 'rdp',
  title: 'RDP sessions',
  filters: [
    { key: 'q', label: 'Search live sessions', type: 'text', placeholder: 'User, PC or app' },
    {
      key: 'server_id',
      label: 'RDP host',
      type: 'select',
      options: [],
      loadOptions: async () => (await api.rdpServers()).items.map((s) => ({ value: String(s.id), label: s.hostname })),
      allLabel: 'All RDP hosts',
    },
    { key: 'branch_id', label: 'Client branch', type: 'branch' },
    {
      key: 'state',
      label: 'Session state',
      type: 'select',
      options: STATES.map((s) => ({ value: s, label: sessionStatus[s].label })),
      allLabel: 'All states',
    },
    {
      key: 'serves',
      label: 'Hosts serving branch',
      type: 'select',
      options: [{ value: 'none', label: 'Serving no branch' }],
      loadOptions: async () => (await api.tree()).map((b) => ({ value: String(b.id), label: `Servers of ${b.name}` })),
      allLabel: 'Servers of all branches',
    },
    { key: 'user', label: 'User (history)', type: 'text', placeholder: 'Username' },
    { key: 'from', label: 'History from', type: 'date' },
    { key: 'to', label: 'History to', type: 'date' },
  ],
  load: async ({ filters, signal, progress }) => {
    const [servers, live, history] = await Promise.all([
      api.rdpServers(),
      api.rdpSessions({ q: filters.q?.trim(), server_id: filters.server_id, branch_id: filters.branch_id }),
      fetchAllPages(
        (offset, limit) =>
          api.rdpHistory({
            username: filters.user?.trim(),
            server_id: filters.server_id,
            from: istDayStart(filters.from),
            to: istDayEnd(filters.to),
            limit,
            offset,
          }),
        { signal, pageSize: 500, cap: 1000, onProgress: (n, total) => progress(`Loading ended sessions: ${n} of ${total}`) },
      ),
    ])
    return { servers: servers.items, live: live.items, history }
  },
  sections: [
    section<RdpData, RdpServer>({
      key: 'hosts',
      title: 'RDP hosts',
      description: 'RDP servers and shared PCs with their sessions and load.',
      rows: (d, f) => d.servers.filter((s) => matchesServesFilter(s, f.serves ?? '') && (!f.server_id || String(s.id) === f.server_id)),
      note: (d, f) => {
        const shown = d.servers.filter((s) => matchesServesFilter(s, f.serves ?? '') && (!f.server_id || String(s.id) === f.server_id))
        const kinds = hostKindsText(countByType(shown))
        return [`${shown.filter((s) => s.online === 'online').length} of ${shown.length} online`, kinds].filter(Boolean).join(' · ')
      },
      fields: [
        text<RdpServer>('host', 'Host', (s) => s.hostname, { width: 'wide' }),
        text<RdpServer>('type', 'Type', (s) => deviceTypeLabel[s.type]),
        status<RdpServer>('online', 'Status', (s) => onlineStatus[s.online]),
        num<RdpServer>('active', 'Active', (s) => s.sessions_active),
        num<RdpServer>('idle', 'Idle', (s) => s.sessions_idle),
        num<RdpServer>('disc', 'Disconnected', (s) => s.sessions_disconnected),
        pct<RdpServer>('cpu', 'CPU', (s) => s.cpu_pct),
        pct<RdpServer>('ram', 'RAM', (s) => s.ram_pct),
        text<RdpServer>(
          'top',
          'Busiest user',
          (s) => {
            const loads = s.online === 'online' ? (s.user_loads ?? []) : []
            const top = [...loads].sort((a, b) => (b.cpu_pct ?? 0) - (a.cpu_pct ?? 0) || (b.mem_pct ?? 0) - (a.mem_pct ?? 0))[0]
            if (!top) return null
            return top.cpu_pct != null ? `${top.username} (CPU ${formatShare(top.cpu_pct)})` : `${top.username} (RAM ${formatShare(top.mem_pct)})`
          },
          { optional: true },
        ),
        text<RdpServer>('serves', 'Serves branch', (s) => s.serves_branch_name, { optional: true }),
        mono<RdpServer>('ip', 'IP address', (s) => s.primary_ip, { optional: true }),
      ],
      empty: 'No RDP host matches these filters.',
    }),
    section<RdpData, RdpSession>({
      key: 'live',
      title: 'Live sessions',
      description: 'Who is connected to an RDP host right now.',
      rows: (d, f) => {
        const ids = new Set(d.servers.filter((s) => matchesServesFilter(s, f.serves ?? '')).map((s) => s.id))
        return d.live.filter((s) => (!f.serves || ids.has(s.server_id)) && (!f.state || s.state === f.state))
      },
      fields: sessionFields(false),
      empty: 'No one is connected to an RDP host right now (or none matches these filters).',
    }),
    section<RdpData, RdpSession>({
      key: 'history',
      title: 'Session history',
      description: 'Ended sessions, newest first.',
      rows: (d) => d.history.items,
      note: (d) => cutNote(d.history.items.length, d.history.total, 'ended sessions', 'newest', 'Pick a shorter period or one user to export the rest.'),
      total: (d) => d.history.total,
      fields: sessionFields(true),
      empty: 'No ended RDP sessions match these filters.',
    }),
  ],
})
