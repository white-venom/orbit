import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Inbox, MapPinned, MonitorDown, Radar, Search, Wand2 } from 'lucide-react'
import { usePending, useTree } from '@/lib/queries'
import { api } from '@/lib/api'
import { categoryChanges, categoryText, NO_CATEGORY_LABEL, selectToCategoryId, useCategories } from '@/lib/categories'
import { useAuth } from '@/lib/auth'
import { relativeTime, absoluteTime, clockTime, shortDate, DASH } from '@/lib/format'
import { deviceNames, isRequestedRoom, setupApi } from '@/lib/setup'
import { AGENT_DEVICE_TYPES, approveTypeDefault, deviceTypeLabel, isRdpOnly } from '@/lib/status'
import type { DeviceSummary, DeviceType } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Checkbox, Input, NativeSelect } from '@/components/ui/form'
import { matchesPending, requestedRoomText } from '@/lib/pending'
import { onlyMultiBranch } from '@/lib/serves'
import { namingMatch, plural } from '@/lib/locations'
import { Popover } from '@/components/ui/popover'
import { EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { DeviceTypeIcon, Mono, NoAgentBadge } from '@/components/domain'
import { CategoryPill } from '@/components/category-pill'
import { ExportButton } from '@/components/export/export-button'
import { KIND_LABEL, onlyListedSince, unknownDisplayName } from '@/lib/unknown-devices'
import { ApproveUnknownDialog, IgnoreButton, IgnoredDevicesCard } from './unknown-devices'
import { InstallAgentButton } from './install-agent-dialog'
import { PushInstallDialog } from './push-install-dialog'

// Plain-English text for the bulk-approve skip codes (docs/api-contract.md).
const SKIP_REASON: Record<string, string> = {
  naming_rule_no_match: 'name does not match a branch and room, choose a room',
  no_room: 'choose a room',
  not_pending: 'already approved',
  not_found: 'no longer exists',
}

/** Where "Approve by name" would put the device, or why it can't: the codes must exist in Locations. */
function NamingRuleText({ hostname }: { hostname: string }) {
  const tree = useTree()
  const m = namingMatch(hostname)
  if (!m) return <span className="text-xs text-subtle">Naming rule: no match · choose a room</span>
  const codes = (
    <span className="font-mono">
      {m.branch}-{m.room}
    </span>
  )
  if (!tree.data) return <span className="text-xs text-muted">Naming rule: {codes}</span>
  const b = tree.data.find((x) => x.code.toUpperCase() === m.branch)
  const r = b?.rooms.find((x) => x.code.toUpperCase() === m.room)
  if (b && r)
    return (
      <span className="text-xs text-muted">
        Naming rule: {codes} → {b.name} → {r.name}
      </span>
    )
  return (
    <span className="text-xs text-warn">
      Naming rule: {codes}: {b ? `${b.name} has no room ${m.room}` : `no branch ${m.branch}`}
    </span>
  )
}

/** "Scan now" button + last scan line for the Unknown devices card. */
function ScanControls() {
  const { can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const status = useQuery({
    queryKey: ['discovery-status'],
    queryFn: api.discoveryStatus,
    refetchInterval: (q) => (q.state.data?.running ? 3000 : 60000),
  })
  const running = status.data?.running ?? false
  const wasRunning = useRef(false)
  useEffect(() => {
    if (wasRunning.current && !running) {
      void qc.invalidateQueries({ queryKey: ['pending'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
    }
    wasRunning.current = running
  }, [running, qc])

  const scan = useMutation({
    mutationFn: api.runDiscovery,
    onSuccess: (r) => {
      toast.success(r.started ? 'Network scan started' : 'A scan is already running')
      void qc.invalidateQueries({ queryKey: ['discovery-status'] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not start the scan'),
  })

  const s = status.data
  if (!s) return null
  const last = s.last_run
  let line: string
  if (!s.enabled) line = 'Network scan is off'
  else if (running) line = 'Scanning…'
  else if (last) {
    // Agent 0.2.4: the finds come from the PCs' own ARP tables.
    const from = last.sources?.includes('agents') && last.agents != null ? ` · from ${plural(last.agents, 'PC')}` : ''
    line = `Last scan: ${relativeTime(last.finished_at ?? last.started_at)} · ${last.found} found · ${last.new} new${from}`
  } else line = 'No scan yet'

  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-sm text-muted">{line}</span>
      {last?.unreliable && !running ? (
        <Tooltip
          content={`These networks answered on almost every address, which the Orbit server's own network causes, so nothing was added or removed from them: ${(last.unreliable_networks ?? []).join(', ') || 'see the notes'}.`}
        >
          <span className="inline-flex" tabIndex={0}>
            <StatusBadge status={{ kind: 'warn', label: 'Not reliable' }} />
          </span>
        </Tooltip>
      ) : null}
      {last && last.errors.length > 0 && !running ? (
        // Every note, on click or tap (was: the first 5, in a hover tooltip).
        <Popover
          title="Notes from the last scan"
          align="end"
          trigger={
            <button type="button" className="text-sm font-medium text-link hover:underline">
              {plural(last.errors.length, 'note')}
            </button>
          }
        >
          <ul className="flex flex-col divide-y divide-border">
            {last.errors.map((e, i) => (
              <li key={i} className="break-words px-3 py-1.5 text-sm">
                {e}
              </li>
            ))}
          </ul>
        </Popover>
      ) : null}
      {s.enabled && can('devices.manage') ? (
        <Button size="sm" icon={<Radar />} loading={scan.isPending || running} onClick={() => scan.mutate()}>
          Scan now
        </Button>
      ) : null}
    </div>
  )
}

export function PendingPage() {
  const pending = usePending()
  const tree = useTree()
  const qc = useQueryClient()
  const toast = useToast()
  const [selected, setSelected] = useState<Set<number>>(new Set())
  // The room picked for "Approve to room"; null = not picked yet, so the suggested room (below) applies.
  const [roomPick, setRoomPick] = useState<string | null>(null)
  const [multiOnly, setMultiOnly] = useState(false)
  // Type picked per device on this page; devices not listed use Orbit's guess (approveTypeDefault).
  const [types, setTypes] = useState<Record<number, DeviceType>>({})
  // Category picked per device here; a device not listed keeps what Orbit Setup asked for (its category).
  // Approve sends categories for the rows the admin changed only, so Setup's choice is never overwritten by accident.
  const [cats, setCats] = useState<Record<number, number | null>>({})
  const [approving, setApproving] = useState<DeviceSummary | null>(null)
  // A scan-found Windows PC to install Orbit on by its IP (PushInstallDialog).
  const [pushing, setPushing] = useState<DeviceSummary | null>(null)
  const { can } = useAuth()
  const canManage = can('devices.manage')
  const categories = useCategories(canManage)
  const canInstall = can('devices.install')
  const typeFor = (d: DeviceSummary): DeviceType => types[d.id] ?? approveTypeDefault(d)
  const categoryFor = (d: DeviceSummary): number | null => (d.id in cats ? cats[d.id] : (d.category?.id ?? null))

  // The search box filters both lists (names, IP, users, Orbit Setup details, the room asked for, …).
  const [q, setQ] = useState('')
  const items = pending.data?.items
  const allAgentDevices = useMemo(() => items?.filter((d) => d.type !== 'unknown') ?? [], [items])
  const multiCount = allAgentDevices.filter((d) => d.rdp_multi_branch).length
  const multiDevices = useMemo(() => onlyMultiBranch(allAgentDevices, multiOnly), [allAgentDevices, multiOnly])
  const agentDevices = useMemo(() => multiDevices.filter((d) => matchesPending(d, q)), [multiDevices, q])
  const allUnknown = useMemo(() => items?.filter((d) => d.type === 'unknown') ?? [], [items])
  const unknown = useMemo(() => allUnknown.filter((d) => matchesPending(d, q)), [allUnknown, q])
  const shownOf = (shown: number, all: number, noun: string) => (q.trim() && shown !== all ? `${shown} of ${plural(all, noun)}` : plural(all, noun))
  const roomCount = tree.data ? tree.data.reduce((s, b) => s + b.rooms.length, 0) : null
  // PCs whose agent replaced an RDP-connected PC record keep that record's room as a suggestion: when every
  // selected device suggests the same room (one the user can see), the room select starts on it.
  const suggestedRoom = useMemo(() => {
    const picked = new Set((items ?? []).filter((d) => selected.has(d.id)).map((d) => d.suggested_room_id ?? null))
    const [only] = [...picked]
    const visible = tree.data?.some((b) => b.rooms.some((r) => r.id === only))
    return picked.size === 1 && only != null && visible ? String(only) : ''
  }, [items, selected, tree.data])
  const roomId = roomPick ?? suggestedRoom
  // PCs installed with Orbit Setup asked for a room: the suggestion says so, and "Approve to requested rooms" puts
  // each of them in its own room (when the selected PCs asked for different rooms).
  const selectedItems = useMemo(() => (items ?? []).filter((d) => selected.has(d.id)), [items, selected])
  const requestedCount = selectedItems.filter(isRequestedRoom).length
  const suggestionFromSetup = selectedItems.length > 0 && selectedItems.every(isRequestedRoom)

  const refresh = (keep: number[] = []) => {
    setSelected(new Set(keep))
    void qc.invalidateQueries({ queryKey: ['pending'] })
    void qc.invalidateQueries({ queryKey: ['devices'] })
    void qc.invalidateQueries({ queryKey: ['tree'] })
    void qc.invalidateQueries({ queryKey: ['overview'] })
  }

  const bulk = useMutation({
    mutationFn: (how: 'naming' | 'room' | 'requested') => {
      const chosen: Record<number, DeviceType> = {}
      for (const d of items ?? []) if (selected.has(d.id) && !isRdpOnly(d)) chosen[d.id] = typeFor(d)
      const changed = categoryChanges(selectedItems, cats)
      if (how === 'requested') return setupApi.approveToRequestedRooms([...selected], chosen, changed)
      // "Approve by name" falls back only to a room the admin picked, never to a suggestion they didn't confirm.
      const fallback = how === 'naming' ? roomPick : roomId
      return api.approveBulk({
        ids: [...selected],
        room_id: fallback ? Number(fallback) : undefined,
        use_naming_rule: how === 'naming',
        types: chosen,
        ...(Object.keys(changed).length ? { categories: changed } : {}),
      })
    },
    onSuccess: (r) => {
      if (r.skipped.length > 0) {
        const why = r.skipped
          .slice(0, 2)
          .map((s) => `${items?.find((d) => d.id === s.id)?.hostname ?? `#${s.id}`} (${SKIP_REASON[s.reason] ?? 'could not be approved'})`)
          .join('; ')
        const more = r.skipped.length > 2 ? ` and ${r.skipped.length - 2} more` : ''
        // The skipped devices stay ticked, so every one of them (not only the two named here) is easy to find.
        toast.error(`${r.approved} approved, ${r.skipped.length} skipped: ${why}${more}. The skipped devices stay selected.`)
      } else toast.success(`${plural(r.approved, 'device')} approved`)
      refresh(r.skipped.map((s) => s.id))
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not approve'),
  })

  // One click for a PC that asked for a room in Orbit Setup: approve it straight to that room (no room picking).
  const quick = useMutation({
    mutationFn: (d: DeviceSummary) => setupApi.approveToRequestedRooms([d.id], { [d.id]: typeFor(d) }, categoryChanges([d], cats)),
    onSuccess: (r, d) => {
      if (r.approved > 0) toast.success(`${deviceNames(d).primary} approved to ${requestedRoomText(d) ?? 'the room it asked for'}`)
      else toast.error(`${deviceNames(d).primary} was not approved: ${SKIP_REASON[r.skipped[0]?.reason] ?? 'try Approve to room'}`)
      refresh([...selected].filter((id) => id !== d.id))
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not approve'),
  })

  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s)
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })
  const allSelected = agentDevices.length > 0 && agentDevices.every((d) => selected.has(d.id))

  const cols: Column<DeviceSummary>[] = [
    {
      key: 'sel',
      header: (
        <input
          type="checkbox"
          aria-label="Select all"
          className="size-4 accent-[var(--primary)]"
          checked={allSelected}
          onChange={() => setSelected(allSelected ? new Set() : new Set(agentDevices.map((d) => d.id)))}
        />
      ),
      cell: (d) => (
        <input
          type="checkbox"
          aria-label={`Select ${d.hostname}`}
          className="size-4 accent-[var(--primary)]"
          checked={selected.has(d.id)}
          onChange={() => toggle(d.id)}
          onClick={(e) => e.stopPropagation()}
        />
      ),
    },
    {
      key: 'host',
      header: 'Hostname',
      sort: (d) => deviceNames(d).primary.toLowerCase(),
      // The serial (Orbit's device ID) goes under the name, so every column fits at 1440 px. A PC set up with Orbit
      // Setup shows its name (alias) first and the Windows name under it.
      cell: (d) => {
        const names = deviceNames(d)
        return (
          <span className="flex items-center gap-2">
            <DeviceTypeIcon type={d.type} />
            <span className="flex min-w-0 flex-col leading-tight">
              <span className="flex items-center gap-2">
                {names.secondary ? (
                  <span className="max-w-44 truncate font-medium" title={names.primary}>
                    {names.primary}
                  </span>
                ) : (
                  <Mono className="font-medium">{d.hostname}</Mono>
                )}
                {/* Icon only (tooltip + screen-reader text), like the Devices list. */}
                {isRdpOnly(d) ? <NoAgentBadge compact /> : null}
              </span>
              {names.secondary ? (
                <span className="relative block max-w-44 truncate font-mono text-xs text-muted" title={`Windows name: ${names.secondary}`}>
                  <span className="sr-only">Windows name: </span>
                  {names.secondary}
                </span>
              ) : null}
              {d.serial ? (
                <span className="relative block max-w-36 truncate font-mono text-xs text-subtle" title={`Serial: ${d.serial}`}>
                  <span className="sr-only">Serial: </span>
                  {d.serial}
                </span>
              ) : null}
            </span>
          </span>
        )
      },
    },
    {
      key: 'place',
      header: 'Placement',
      // Where "Approve by name" would put the device (or why it can't), why the RDP placement rule left it here or the
      // room it asked for in Orbit Setup, and what Setup sent: the PC's user, department, asset tag and the consent.
      className: 'whitespace-normal',
      cell: (d) => {
        const facts = [d.assigned_user, d.department, d.asset_tag].filter(Boolean)
        return (
          <span className="flex min-w-44 flex-col items-start gap-0.5">
            <NamingRuleText hostname={d.hostname} />
            {d.placement_note ? (
              <span className="flex flex-wrap items-center gap-1.5">
                {d.rdp_multi_branch ? <StatusBadge status={{ kind: 'warn', label: 'Several branches' }} /> : null}
                <span className="text-xs text-muted">{d.placement_note}</span>
              </span>
            ) : null}
            {facts.length ? <span className="text-xs text-text">{facts.join(' · ')}</span> : null}
            {d.consent ? (
              <Tooltip content={`Agreed by ${d.consent.by ?? 'the PC’s user'} on ${absoluteTime(d.consent.at)}`}>
                <span className="mt-0.5 inline-flex">
                  <StatusBadge status={{ kind: 'ok', label: 'Consent given' }} />
                </span>
              </Tooltip>
            ) : null}
          </span>
        )
      },
    },
    {
      key: 'type',
      header: 'Type',
      sort: (d) => typeFor(d),
      className: 'whitespace-normal',
      // Orbit's guess (OS, chassis, users) pre-selects the type; the admin confirms or changes it on approval.
      cell: (d) => {
        const guess = d.type_guess && d.type_guess_reason ? (
          <span className="text-xs text-muted">
            Guess: {deviceTypeLabel[d.type_guess]} · {d.type_guess_reason}
          </span>
        ) : null
        if (!canManage || isRdpOnly(d))
          return (
            <span className="flex w-36 flex-col gap-0.5">
              <span>{deviceTypeLabel[d.type]}</span>
              {guess}
              {d.category ? <CategoryPill category={d.category} /> : null}
            </span>
          )
        const options = AGENT_DEVICE_TYPES.includes(typeFor(d)) ? AGENT_DEVICE_TYPES : [typeFor(d), ...AGENT_DEVICE_TYPES]
        // The category (Admin › Categories) sits under the type, so the table keeps its width: what Orbit Setup asked
        // for is preselected; the admin can change it before approving.
        const cats = categories.data?.items ?? []
        const own = d.category && !cats.some((c) => c.id === d.category?.id) ? d.category : null
        const catValue = categoryFor(d)
        return (
          <span className="flex w-36 flex-col gap-1">
            <NativeSelect
              aria-label={`Type for ${d.hostname}`}
              className="h-7 w-36 text-sm"
              value={typeFor(d)}
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => e.stopPropagation()}
              onChange={(e) => setTypes((t) => ({ ...t, [d.id]: e.target.value as DeviceType }))}
            >
              {options.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
            {guess}
            <NativeSelect
              aria-label={`Category for ${d.hostname}`}
              className="h-7 w-36 text-sm"
              value={catValue === null ? '' : String(catValue)}
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => e.stopPropagation()}
              onChange={(e) => setCats((c) => ({ ...c, [d.id]: selectToCategoryId(e.target.value) }))}
            >
              <option value="">{NO_CATEGORY_LABEL}</option>
              {own ? <option value={own.id}>{categoryText(own)}</option> : null}
              {cats.map((c) => (
                <option key={c.id} value={c.id}>
                  {categoryText(c)}
                </option>
              ))}
            </NativeSelect>
          </span>
        )
      },
    },
    { key: 'ip', header: 'IP', mono: true, sort: (d) => d.primary_ip, cell: (d) => d.primary_ip ?? DASH },
    {
      key: 'os',
      header: 'Windows and user',
      sort: (d) => d.os_name,
      // Long values ("Windows Server 2022 Standard", "WIN-OBU4J742GQC\Pankaj") are cut with "…" (full text on hover).
      cell: (d) =>
        d.os_name || d.logged_in_user ? (
          <span className="flex flex-col leading-tight">
            <span className="block max-w-40 truncate" title={d.os_name ?? undefined}>
              {d.os_name ?? <span className="text-subtle">Windows not reported</span>}
            </span>
            {d.logged_in_user ? (
              <span className="relative block max-w-40 truncate text-xs text-subtle" title={`Logged in: ${d.logged_in_user}`}>
                <span className="sr-only">Logged in: </span>
                {d.logged_in_user}
              </span>
            ) : null}
          </span>
        ) : (
          DASH
        ),
      hideBelow: 'lg',
    },
    {
      key: 'requested',
      header: 'Requested',
      // When the PC asked to join: its Orbit Setup details, else when Orbit first saw it. Newest first by default.
      sort: (d) => (d.requested_at ? Date.parse(d.requested_at) : null),
      // Day and time without the year ("05 Oct, 10:48"; the full date on hover), so every column fits at 1440 px.
      cell: (d) =>
        d.requested_at ? (
          <span className="flex flex-col whitespace-nowrap leading-tight" title={absoluteTime(d.requested_at)}>
            <span>
              {shortDate(d.requested_at)}, {clockTime(d.requested_at)}
            </span>
            <span className="text-xs text-subtle">{relativeTime(d.requested_at)}</span>
          </span>
        ) : (
          DASH
        ),
    },
    {
      key: 'seen',
      header: 'Last seen',
      align: 'right',
      sort: (d) => (d.last_seen_at ? Date.parse(d.last_seen_at) : null),
      cell: (d) => (
        <Tooltip content={absoluteTime(d.last_seen_at)}>
          <span className="text-muted">{relativeTime(d.last_seen_at)}</span>
        </Tooltip>
      ),
    },
    ...(canManage
      ? [
          {
            key: 'approve',
            header: <span className="sr-only">Approve</span>,
            align: 'right' as const,
            cell: (d: DeviceSummary) =>
              isRequestedRoom(d) && !isRdpOnly(d) ? (
                <Tooltip content={`Approve to ${requestedRoomText(d) ?? 'the room it asked for'} (asked for in Orbit Setup)`}>
                  <Button
                    size="sm"
                    variant="primary"
                    icon={<Check />}
                    aria-label={`Approve ${deviceNames(d).primary} to ${requestedRoomText(d) ?? 'the room it asked for'}`}
                    loading={quick.isPending && quick.variables?.id === d.id}
                    onClick={(e) => {
                      e.stopPropagation()
                      quick.mutate(d)
                    }}
                  >
                    Approve
                  </Button>
                </Tooltip>
              ) : null,
          },
        ]
      : []),
  ]

  const unknownCols: Column<DeviceSummary>[] = [
    { key: 'ip', header: 'IP', mono: true, sort: (d) => d.primary_ip, cell: (d) => d.primary_ip ?? DASH },
    {
      key: 'host',
      header: 'Name (if known)',
      mono: true,
      cell: (d) => (d.hostname && d.hostname !== d.primary_ip ? d.hostname : DASH),
    },
    {
      key: 'kind',
      header: 'Looks like',
      sort: (d) => d.guessed_kind ?? '',
      cell: (d) => (d.guessed_kind ? (KIND_LABEL[d.guessed_kind] ?? 'Unknown') : <span className="text-subtle">Not known</span>),
    },
    { key: 'where', header: 'Branch', cell: (d) => d.branch_name ?? <span className="text-subtle">Not known</span> },
    {
      key: 'found',
      header: 'First found',
      sort: (d) => (d.requested_at ? Date.parse(d.requested_at) : null),
      cell: (d) =>
        d.requested_at ? (
          <Tooltip content={relativeTime(d.requested_at)}>
            <span className="whitespace-nowrap text-muted">{absoluteTime(d.requested_at)}</span>
          </Tooltip>
        ) : (
          DASH
        ),
      hideBelow: 'lg',
    },
    {
      key: 'seen',
      header: 'Last seen',
      align: 'right',
      sort: (d) => (d.last_seen_at ? Date.parse(d.last_seen_at) : null),
      // "Last seen" = a PC confirmed it answered. A PC's network list keeps old entries for days, so the scan can
      // still find a device that left: then the line under it says so (QA 2026-10-04).
      cell: (d) =>
        onlyListedSince(d) ? (
          <Tooltip
            content={`A PC last saw it answer ${d.last_seen_at ? absoluteTime(d.last_seen_at) : 'never'}. The last scan (${absoluteTime(d.discovery_listed_at)}) still found it only as an old entry in a PC's network list: it may have left the network.`}
          >
            <span tabIndex={0} className="inline-flex flex-col items-end rounded-sm leading-tight">
              <span>{relativeTime(d.last_seen_at)}</span>
              <span className="text-xs text-subtle">old entry, listed {relativeTime(d.discovery_listed_at)}</span>
            </span>
          </Tooltip>
        ) : (
          relativeTime(d.last_seen_at)
        ),
    },
    ...(canManage
      ? [
          {
            key: 'actions',
            header: <span className="sr-only">Actions</span>,
            align: 'right' as const,
            cell: (d: DeviceSummary) => (
              <span className="inline-flex gap-1">
                {/* A Windows PC the scan found: install Orbit on it by its IP, through an Orbit PC on its network. */}
                {canInstall && d.guessed_kind === 'windows' && d.primary_ip ? (
                  <Button size="sm" icon={<MonitorDown />} aria-label={`Install Orbit on ${unknownDisplayName(d)}`} onClick={() => setPushing(d)}>
                    Install Orbit…
                  </Button>
                ) : null}
                <Button size="sm" icon={<Check />} aria-label={`Approve ${unknownDisplayName(d)}`} onClick={() => setApproving(d)}>
                  Approve…
                </Button>
                <IgnoreButton device={d} />
              </span>
            ),
          },
        ]
      : []),
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Pending devices"
        description="New PCs appear here after Orbit is installed, or when they first connect to an RDP server. Approve them and assign a room."
        actions={
          <>
            <Freshness asOf={pending.data?.as_of} onRefresh={() => void pending.refetch()} refreshing={pending.isFetching} />
            <ExportButton page="pending" params={{ q, multi: multiOnly ? '1' : '' }} />
            <InstallAgentButton label="Install agent on a PC" />
          </>
        }
      />
      {pending.isError && !pending.data ? (
        <Card>
          <ErrorState error={pending.error} onRetry={() => void pending.refetch()} />
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          <div className="relative w-full sm:w-96">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input
              type="search"
              aria-label="Search pending devices"
              placeholder="Search name, IP, user, room…"
              className="pl-8"
              value={q}
              onChange={(e) => {
                const v = e.target.value
                setQ(v)
                // Bulk approve acts only on rows you can see: a search drops ticked rows it hides.
                setSelected((s) => new Set([...s].filter((id) => multiDevices.some((d) => d.id === id && matchesPending(d, v)))))
              }}
            />
          </div>
          <Card>
            <CardHeader
              title="Waiting for approval"
              description={shownOf(agentDevices.length, multiDevices.length, 'device')}
              actions={
                selected.size > 0 ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm text-muted">{selected.size} selected</span>
                    <Button size="sm" icon={<Wand2 />} loading={bulk.isPending && bulk.variables === 'naming'} onClick={() => bulk.mutate('naming')}>
                      Approve by name
                    </Button>
                    {requestedCount > 0 && !suggestedRoom ? (
                      <Tooltip content="Each PC goes to the room it asked for in Orbit Setup">
                        <Button
                          size="sm"
                          icon={<MapPinned />}
                          loading={bulk.isPending && bulk.variables === 'requested'}
                          onClick={() => bulk.mutate('requested')}
                        >
                          Approve to requested rooms
                        </Button>
                      </Tooltip>
                    ) : null}
                    <NativeSelect aria-label="Room" className="h-7 w-52 text-sm" value={roomId} onChange={(e) => setRoomPick(e.target.value)}>
                      <option value="">Choose room…</option>
                      {(tree.data ?? []).map((b) => (
                        <optgroup key={b.id} label={b.name}>
                          {b.rooms.length === 0 ? (
                            <option disabled value="">
                              No rooms yet. Add one in Locations
                            </option>
                          ) : null}
                          {b.rooms.map((r) => (
                            <option key={r.id} value={r.id}>
                              {b.name} → {r.name}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                    </NativeSelect>
                    {roomPick === null && suggestedRoom ? (
                      <span className="text-xs text-muted">
                        {suggestionFromSetup ? 'Suggested: the room asked for in Orbit Setup' : 'Suggested: its room as an RDP-connected PC'}
                      </span>
                    ) : null}
                    {roomCount === 0 ? (
                      <Link to="/admin/locations" className="text-sm font-medium text-link hover:underline">
                        No rooms yet: add one in Locations
                      </Link>
                    ) : null}
                    <Button
                      size="sm"
                      variant="primary"
                      icon={<Check />}
                      disabled={!roomId}
                      loading={bulk.isPending && bulk.variables === 'room'}
                      onClick={() => bulk.mutate('room')}
                    >
                      Approve to room
                    </Button>
                  </div>
                ) : null
              }
            />
            <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2">
              <Checkbox
                checked={multiOnly}
                onCheckedChange={(v) => {
                  setMultiOnly(v)
                  setSelected(new Set())
                }}
                label={`Only PCs that use RDP servers of several branches (${multiCount})`}
              />
            </div>
            <DataTable
              caption="Pending devices"
              rows={pending.data ? agentDevices : undefined}
              loading={pending.isLoading}
              columns={cols}
              rowKey={(d) => d.id}
              onRowClick={(d) => toggle(d.id)}
              empty={
                q.trim() && multiDevices.length > 0 ? (
                  <EmptyState icon={<Search />} title="No pending device matches the search" />
                ) : multiOnly ? (
                  <EmptyState icon={<Inbox />} title="No pending PC uses servers of several branches" />
                ) : (
                  <EmptyState icon={<Inbox />} title="No pending devices">
                    Install Orbit on a new PC with Orbit Setup and it appears here within 1–2 minutes, with the details
                    it was given.
                  </EmptyState>
                )
              }
            />
          </Card>

          <Card>
            <CardHeader
              title={
                <span className="flex items-center gap-2">
                  Unknown devices{' '}
                  <StatusBadge status={{ kind: 'unknown', label: q.trim() && unknown.length !== allUnknown.length ? `${unknown.length} of ${allUnknown.length}` : `${allUnknown.length}` }} />
                </span>
              }
              description="Found by the network scan but without an agent (phones, laptops, printers)"
              actions={<ScanControls />}
            />
            <DataTable
              caption="Unknown devices"
              rows={pending.data ? unknown : undefined}
              loading={pending.isLoading}
              columns={unknownCols}
              rowKey={(d) => d.id}
              empty={<EmptyState title={q.trim() && allUnknown.length > 0 ? 'No unknown device matches the search' : 'No unknown devices'} />}
            />
            {canManage && allUnknown.length > 0 ? (
              <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                Approve a printer, switch or other device to give it a room and a name, or ignore it (a phone, a guest
                laptop). Ignored devices stay hidden when the scan finds them again.
              </p>
            ) : null}
          </Card>
          <IgnoredDevicesCard />
        </div>
      )}
      {approving ? <ApproveUnknownDialog key={approving.id} device={approving} branches={tree.data ?? []} onClose={() => setApproving(null)} /> : null}
      {pushing?.primary_ip ? (
        <PushInstallDialog key={pushing.id} open initialTargets={[pushing.primary_ip]} onOpenChange={(v) => !v && setPushing(null)} />
      ) : null}
    </div>
  )
}
