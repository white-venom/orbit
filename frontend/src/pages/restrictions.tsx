// Control → Restrictions (Phase 3, req 27): USB storage, downloads, copy-paste in RDP sessions and the other blocks.
// Tabs: Profiles (super admins edit), Assignments (branch → room tree, with each one's effective profile), Compliance
// (required vs actual per PC), Unlocks (active with a countdown, history) and Blocked activity. Report only first:
// nothing changes on a PC until a super admin switches a setting to Enforce. The PC side is agent 0.3.0.
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Landmark, Pause, Pencil, Play, Plus, RefreshCw, Settings2, ShieldBan, ShieldCheck, Trash2 } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { jobPath } from '@/lib/jobs'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  compliantText,
  countdown,
  DEVICE_STATE_FILTERS,
  deviceStateView,
  isAlways,
  MODE_HELP,
  MODE_LABEL,
  parseSiteText,
  placeText,
  profileError,
  programListText,
  restrictionsApi,
  SETTING_STATE_FILTERS,
  settingLabel,
  settingStateView,
  settingSummary,
  siteListError,
  SOURCE_LABEL,
  useRestrictionsSummary,
  valueLabel,
  type Blocked,
  type CatalogSetting,
  type ChangeWindow,
  type ComplianceItem,
  type ComplianceQuery,
  type Mode,
  type Profile,
  type ProfileSetting,
  type RestrictionsSummary,
  type Unlock,
} from '@/lib/restrictions'
import { EnforcedOn } from '@/components/enforce-switch'
import { PcUserLine } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { RangeSwitch } from '@/components/data-usage'
import { RequestsTab, RequestsTabLabel } from '@/components/restriction-requests'
import { SiteListEditor } from '@/components/site-list-editor'
import { ProgramListEditor } from '@/components/program-list-editor'
import { ProfileCompare } from '@/components/profile-compare'
import { ExportButton } from '@/components/export/export-button'
import { useExportFilters } from '@/lib/export/page-filters'

const TABS = ['profiles', 'assignments', 'compliance', 'unlocks', 'requests', 'blocked'] as const
type Tab = (typeof TABS)[number]
const MODES: Mode[] = ['off', 'report', 'enforce']
const textareaCls =
  'min-h-20 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

export function RestrictionsPage() {
  const summary = useRestrictionsSummary()
  const [params, setParams] = useSearchParams()
  const wanted = params.get('tab') as Tab | null
  const tab: Tab = wanted && TABS.includes(wanted) ? wanted : 'compliance'
  const s = summary.data
  const [pausing, setPausing] = useState(false)
  const [rules, setRules] = useState(false)

  const setTab = (t: string) => {
    const p = new URLSearchParams(window.location.search)
    p.set('tab', t)
    setParams(p, { replace: true })
  }

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Restrictions"
        description="USB storage, downloads, copy-paste and the other blocks, per profile. Report only first: nothing changes on a PC until a setting is set to Enforce."
        actions={
          <>
            <ExportButton
              page="restrictions"
              params={{
                state: params.get('state'),
                setting: params.get('setting'),
                branch: params.get('branch_id'),
                room: params.get('room_id'),
                profile: params.get('profile_id'),
              }}
            />
            {s?.rights.edit_profiles ? (
              <>
                <Button icon={<Settings2 />} onClick={() => setRules(true)}>
                  Rules
                </Button>
                {s.paused.on ? (
                  <Button variant="primary" icon={<Play />} onClick={() => setPausing(true)}>
                    End pause
                  </Button>
                ) : (
                  <Button variant="danger" icon={<Pause />} onClick={() => setPausing(true)}>
                    Emergency pause
                  </Button>
                )}
              </>
            ) : null}
          </>
        }
      />
      {summary.isError && !s ? (
        <Card>
          <ErrorState error={summary.error} onRetry={() => void summary.refetch()} />
        </Card>
      ) : (
        <>
          <div className="mb-6 flex flex-col gap-2">
            {s?.paused.on ? (
              <Banner kind="warn" icon={<Pause />} title="Emergency pause is on">
                Every restriction is off on every PC (online PCs at once, the others within 15 minutes)
                {s.paused.by ? `. Paused by ${s.paused.by}` : ''}
                {s.paused.at ? ` on ${absoluteTime(s.paused.at)}` : ''}
                {s.paused.reason ? `: ${s.paused.reason}` : ''}.
              </Banner>
            ) : null}
          </div>
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList>
              <TabsTrigger value="profiles">Profiles</TabsTrigger>
              <TabsTrigger value="assignments">Assignments</TabsTrigger>
              <TabsTrigger value="compliance">Compliance</TabsTrigger>
              <TabsTrigger value="unlocks">Unlocks</TabsTrigger>
              <TabsTrigger value="requests">
                <RequestsTabLabel />
              </TabsTrigger>
              <TabsTrigger value="blocked">Blocked activity</TabsTrigger>
            </TabsList>
            <TabsContent value="profiles" className="mt-4">
              <ProfilesTab summary={s} />
            </TabsContent>
            <TabsContent value="assignments" className="mt-4">
              <AssignmentsTab />
            </TabsContent>
            <TabsContent value="compliance" className="mt-4">
              <ComplianceTab summary={s} />
            </TabsContent>
            <TabsContent value="unlocks" className="mt-4">
              <UnlocksTab />
            </TabsContent>
            <TabsContent value="requests" className="mt-4">
              <RequestsTab summary={s} />
            </TabsContent>
            <TabsContent value="blocked" className="mt-4">
              <BlockedTab />
            </TabsContent>
          </Tabs>
          {s ? (
            <div className="mt-6">
              <WindowNote s={s} />
            </div>
          ) : null}
        </>
      )}
      {pausing && s ? <PauseDialog paused={s.paused.on} onClose={() => setPausing(false)} /> : null}
      {rules && s ? <RulesDialog s={s} onClose={() => setRules(false)} /> : null}
    </div>
  )
}

function WindowNote({ s }: { s: RestrictionsSummary }) {
  const w = s.window
  const when = `${w.start}–${w.end} India time${w.weekends ? ' and weekends' : ''}`
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted">
      <Landmark className="size-4 text-subtle" aria-hidden />
      <span>
        Trading PCs get stricter changes only when the market is closed and the change window is open ({when}).
      </span>
      {s.market.open ? (
        <StatusBadge status={{ kind: 'info', label: `Market open: ${s.market.segments.join(', ')} until ${s.market.until}` }} />
      ) : s.in_window ? (
        <StatusBadge status={{ kind: 'ok', label: 'Change window open' }} />
      ) : (
        <StatusBadge status={{ kind: 'unknown', label: 'Change window closed' }} />
      )}
    </p>
  )
}

// ---- Profiles ----------------------------------------------------------------------------------------------------

function ProfilesTab({ summary }: { summary: RestrictionsSummary | undefined }) {
  const q = useQuery({ queryKey: ['restrictions', 'profiles'], queryFn: restrictionsApi.profiles })
  const qc = useQueryClient()
  const toast = useToast()
  const canEdit = !!summary?.rights.edit_profiles
  const [editing, setEditing] = useState<Profile | 'new' | null>(null)
  const [removing, setRemoving] = useState<Profile | null>(null)
  const catalog = q.data?.catalog ?? summary?.catalog
  const remove = useMutation({
    mutationFn: (p: Profile) => restrictionsApi.deleteProfile(p.id),
    onSuccess: () => {
      setRemoving(null)
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success('Profile deleted')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  // Request 174: the same profiles side by side (?view=compare), read-only.
  const [params, setParams] = useSearchParams()
  const view = params.get('view') === 'compare' ? 'compare' : 'cards'
  const setView = (v: 'cards' | 'compare') => {
    const next = new URLSearchParams(params)
    if (v === 'compare') next.set('view', 'compare')
    else next.delete('view')
    setParams(next, { replace: true })
  }
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />
  if (!q.data || !catalog)
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-40 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    )
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">
          {canEdit ? 'Super admins edit profiles: they reach every PC that uses them.' : 'Only super admins can change profiles.'}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-md border border-border p-0.5" role="group" aria-label="How to show the profiles">
            {(['cards', 'compare'] as const).map((v) => (
              <button
                key={v}
                type="button"
                aria-pressed={view === v}
                onClick={() => setView(v)}
                className={
                  view === v ? 'rounded px-2.5 py-1 text-sm font-medium bg-surface-2 text-text' : 'rounded px-2.5 py-1 text-sm text-muted hover:text-text'
                }
              >
                {v === 'cards' ? 'Cards' : 'Compare'}
              </button>
            ))}
          </div>
          {canEdit && view === 'cards' ? (
            <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
              New profile
            </Button>
          ) : null}
        </div>
      </div>
      {view === 'compare' ? <ProfileCompare catalog={catalog} profiles={q.data.items} /> : null}
      <div className={view === 'compare' ? 'hidden' : 'grid grid-cols-1 gap-4 xl:grid-cols-2'}>
        {q.data.items.map((p) => (
          <Card key={p.id}>
            <CardHeader
              title={p.name}
              description={`${p.devices} ${p.devices === 1 ? 'PC' : 'PCs'} · version ${p.version} · changed ${relativeTime(p.updated_at)} by ${p.updated_by}`}
              actions={
                canEdit ? (
                  <>
                    <Tooltip content="Edit">
                      <Button size="icon-sm" variant="ghost" aria-label={`Edit ${p.name}`} onClick={() => setEditing(p)}>
                        <Pencil />
                      </Button>
                    </Tooltip>
                    {p.used_by.length === 0 ? (
                      <Tooltip content="Delete">
                        <Button size="icon-sm" variant="ghost" aria-label={`Delete ${p.name}`} onClick={() => setRemoving(p)}>
                          <Trash2 />
                        </Button>
                      </Tooltip>
                    ) : null}
                  </>
                ) : undefined
              }
            />
            <CardBody className="flex flex-col gap-3">
              {p.description ? <p className="text-sm text-muted">{p.description}</p> : null}
              <p className="text-xs text-subtle">Used by: {p.used_by.length ? p.used_by.join(' · ') : 'nobody yet'}</p>
              <dl className="grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
                {catalog.map((c) => {
                  const st = p.settings[c.key]
                  return (
                    <div key={c.key} className="flex items-baseline justify-between gap-3 border-b border-border py-1 text-sm">
                      <dt className="text-muted">{c.label}</dt>
                      <dd
                        className={
                          st?.mode === 'enforce' ? 'text-right font-medium text-text' : st?.mode === 'report' ? 'text-right text-info' : 'text-right text-subtle'
                        }
                        title={c.programs?.length && st && st.mode !== 'off' && st.value === 'blocked' ? programListText(c.programs, st.items, st.custom) : undefined}
                      >
                        {settingSummary(catalog, c.key, st)}
                      </dd>
                    </div>
                  )
                })}
              </dl>
            </CardBody>
          </Card>
        ))}
      </div>
      {editing ? (
        <ProfileDialog catalog={catalog} profile={editing === 'new' ? null : editing} onClose={() => setEditing(null)} />
      ) : null}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(v) => !v && setRemoving(null)}
        title={removing ? `Delete the profile "${removing.name}"?` : ''}
        body="It is not assigned anywhere, so no PC changes."
        confirmLabel="Delete profile"
        loading={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing)}
      />
    </div>
  )
}

function blankSettings(catalog: CatalogSetting[]): Record<string, ProfileSetting> {
  return Object.fromEntries(catalog.map((c) => [c.key, { mode: 'off' as Mode, value: c.values[0]?.value ?? '', ssids: [] }]))
}

function ProfileDialog({ catalog, profile, onClose }: { catalog: CatalogSetting[]; profile: Profile | null; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [name, setName] = useState(profile?.name ?? '')
  const [description, setDescription] = useState(profile?.description ?? '')
  const [settings, setSettings] = useState<Record<string, ProfileSetting>>(() => ({
    ...blankSettings(catalog),
    ...(profile?.settings ?? {}),
  }))
  const [ssidText, setSsidText] = useState((profile?.settings.wifi_office_only?.ssids ?? []).join(', '))
  const [siteText, setSiteText] = useState((profile?.settings.websites?.sites ?? []).join('\n'))
  const [error, setError] = useState<string | null>(null)
  const change = (key: string, patch: Partial<ProfileSetting>) => setSettings((s) => ({ ...s, [key]: { ...s[key], ...patch } }))
  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: name.trim(),
        description: description.trim(),
        settings: {
          ...settings,
          wifi_office_only: {
            ...settings.wifi_office_only,
            ssids: ssidText
              .split(',')
              .map((x) => x.trim())
              .filter(Boolean),
          },
          ...(settings.websites ? { websites: { ...settings.websites, sites: parseSiteText(siteText) } } : {}),
        },
      }
      return profile ? restrictionsApi.updateProfile(profile.id, body) : restrictionsApi.createProfile(body)
    },
    onSuccess: (p) => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success(profile ? `Saved "${p.name}": PCs pick it up at their next check` : `Profile "${p.name}" made`)
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })
  function submit() {
    const ssids = ssidText
      .split(',')
      .map((x) => x.trim())
      .filter(Boolean)
    const bad = profileError(name, {
      ...settings,
      wifi_office_only: { ...settings.wifi_office_only, ssids },
      ...(settings.websites ? { websites: { ...settings.websites, sites: parseSiteText(siteText) } } : {}),
    })
    setError(bad)
    if (!bad) save.mutate()
  }
  const enforcing = Object.values(settings).some((s) => s.mode === 'enforce')
  return (
    <Dialog
      open
      size="detail"
      onOpenChange={(v) => !v && onClose()}
      title={profile ? `Edit profile "${profile.name}"` : 'New restriction profile'}
      description="Off: Orbit leaves it alone. Report only: nothing changes, the PC says what would change. Enforce: set and kept on the PC."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={save.isPending}>
            {profile ? 'Save profile' : 'Make profile'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Name">{(p) => <Input {...p} value={name} maxLength={80} onChange={(e) => setName(e.target.value)} />}</Field>
          <Field label="Description">
            {(p) => <Input {...p} value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} />}
          </Field>
        </div>
        {enforcing ? (
          <Banner kind="info" title="Enforce changes PCs">
            Pilot first: give the profile to one room, check the Compliance tab, then widen. Trading PCs take stricter
            changes only in the change window.
          </Banner>
        ) : null}
        <ul className="flex flex-col divide-y divide-border rounded-md border border-border">
          {catalog.map((c) => {
            const st = settings[c.key]
            return (
              <li key={c.key} className="flex flex-col gap-2 px-3 py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="min-w-0">
                    <span className="text-sm font-medium text-text">{c.label}</span>
                    <span className="block text-xs text-subtle">{c.help}</span>
                  </span>
                  <RangeSwitch
                    label={`${c.label}: mode`}
                    value={st.mode}
                    options={MODES.map((m) => ({ value: m, label: MODE_LABEL[m] }))}
                    onChange={(m) => change(c.key, { mode: m })}
                  />
                </div>
                {st.mode !== 'off' ? (
                  <div className="flex flex-wrap items-end gap-3">
                    <Field label={`${c.label}: value`} className="min-w-48 flex-1">
                      {(p) => (
                        <NativeSelect {...p} value={st.value} onChange={(e) => change(c.key, { value: e.target.value })}>
                          {c.values.map((v) => (
                            <option key={v.value} value={v.value}>
                              {v.label}
                            </option>
                          ))}
                        </NativeSelect>
                      )}
                    </Field>
                    {c.key === 'wifi_office_only' && st.value === 'on' ? (
                      <Field label="Office Wi-Fi networks (SSIDs, comma-separated)" className="min-w-48 flex-1">
                        {(p) => <Input {...p} value={ssidText} placeholder="OFFICE-HO, OFFICE-BR1" onChange={(e) => setSsidText(e.target.value)} />}
                      </Field>
                    ) : null}
                    {c.key === 'websites' ? (
                      <SiteListEditor
                        label={st.value === 'allow' ? 'Sites that may open' : 'Sites to block'}
                        text={siteText}
                        onChange={setSiteText}
                        max={900}
                        help={st.value === 'allow' ? 'Every other site is blocked.' : 'Everything else opens.'}
                        className="basis-full"
                      />
                    ) : null}
                    {c.programs?.length && st.value === 'blocked' ? (
                      <ProgramListEditor
                        label={st.mode === 'report' ? 'Programs to report' : 'Programs to block'}
                        programs={c.programs}
                        items={st.items}
                        custom={st.custom}
                        maxCustom={c.max_custom ?? undefined}
                        onChange={(items, custom) => change(c.key, { items, custom })}
                      />
                    ) : null}
                  </div>
                ) : null}
                {st.mode === 'enforce' ? (
                  <p className="text-xs text-warn">Enforces only on PCs you switch on; the others report.</p>
                ) : null}
                <span className="sr-only">{MODE_HELP[st.mode]}</span>
              </li>
            )
          })}
        </ul>
        {profile ? <EnforcedOn profileId={profile.id} /> : null}
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

// ---- Assignments -------------------------------------------------------------------------------------------------

interface PickerProps {
  label: string
  value: number | null
  inherited: string | null
  disabled: boolean
  onChange: (v: number | null) => void
  allowNone?: boolean
  profiles: { id: number; name: string }[]
  busy: boolean
}

function ProfilePicker({ label, value, inherited, disabled, onChange, allowNone = true, profiles, busy }: PickerProps) {
  return (
    <NativeSelect
      aria-label={label}
      className="w-full sm:w-64"
      value={value ?? ''}
      disabled={disabled || busy}
      onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
    >
      {allowNone ? <option value="">{inherited ? `Inherit: ${inherited}` : 'Inherit'}</option> : null}
      {profiles.map((p) => (
        <option key={p.id} value={p.id}>
          {p.name}
        </option>
      ))}
    </NativeSelect>
  )
}

function AssignmentsTab() {
  const q = useQuery({ queryKey: ['restrictions', 'assignments'], queryFn: restrictionsApi.assignments })
  const qc = useQueryClient()
  const toast = useToast()
  const assign = useMutation({
    mutationFn: restrictionsApi.assign,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success('Saved: the PCs pick up their new profile at their next check (within 15 minutes)')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />
  const a = q.data
  if (!a) return <Skeleton className="h-64 w-full" />
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="For everyone" description="The most specific one wins: the PC's own profile, then (RDP servers and shared PCs) the RDP-host profile, then its room, its branch, the default." />
        <CardBody className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm text-text">Default for every PC</span>
            <ProfilePicker
                  profiles={a.profiles}
                  busy={assign.isPending}
              label="Default profile"
              value={a.default.profile_id}
              inherited={null}
              allowNone={false}
              disabled={!a.can_assign_base}
              onChange={(v) => assign.mutate({ target: 'default', profile_id: v })}
            />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm text-text">RDP servers and shared PCs</span>
            <ProfilePicker
                  profiles={a.profiles}
                  busy={assign.isPending}
              label="Profile for RDP servers and shared PCs"
              value={a.rdp_hosts.profile_id}
              inherited={a.default.profile_name}
              disabled={!a.can_assign_base}
              onChange={(v) => assign.mutate({ target: 'rdp_hosts', profile_id: v })}
            />
          </div>
          {!a.can_assign_base ? <p className="text-xs text-subtle">Only super admins change these two.</p> : null}
        </CardBody>
      </Card>
      <Card>
        <CardHeader title="Branches and rooms" />
        <ul className="divide-y divide-border">
          {a.branches.map((b) => (
            <li key={b.id} className="px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="min-w-0">
                  <span className="font-medium text-text">{b.name}</span>
                  <span className="block text-xs text-subtle">
                    Uses {b.effective.profile_name ?? 'no profile'} ({SOURCE_LABEL[b.effective.source] ?? b.effective.source})
                  </span>
                </span>
                <ProfilePicker
                  profiles={a.profiles}
                  busy={assign.isPending}
                  label={`Profile for ${b.name}`}
                  value={b.profile_id}
                  inherited={a.default.profile_name}
                  disabled={!b.can_assign}
                  onChange={(v) => assign.mutate({ target: 'branch', target_id: b.id, profile_id: v })}
                />
              </div>
              {b.rooms.length > 0 ? (
                <ul className="mt-2 flex flex-col gap-2 border-l border-border pl-4">
                  {b.rooms.map((r) => (
                    <li key={r.id} className="flex flex-wrap items-center justify-between gap-2">
                      <span className="min-w-0">
                        <span className="text-sm text-text">{r.name}</span>
                        <span className="block text-xs text-subtle">
                          {r.devices} {r.devices === 1 ? 'PC' : 'PCs'} · uses {r.effective.profile_name ?? 'no profile'} (
                          {SOURCE_LABEL[r.effective.source] ?? r.effective.source})
                        </span>
                      </span>
                      <ProfilePicker
                  profiles={a.profiles}
                  busy={assign.isPending}
                        label={`Profile for ${b.name} → ${r.name}`}
                        value={r.profile_id}
                        inherited={b.effective.profile_name}
                        disabled={!r.can_assign}
                        onChange={(v) => assign.mutate({ target: 'room', target_id: r.id, profile_id: v })}
                      />
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
          {a.branches.length === 0 ? <li className="px-4 py-6 text-sm text-subtle">No branches you can see.</li> : null}
        </ul>
      </Card>
      <Card>
        <CardHeader title="PCs with their own profile" description="Set on the PC's page (Restrictions card) or here." />
        {a.devices.length === 0 ? (
          <p className="px-4 py-4 text-sm text-subtle">None: every PC takes its room's, branch's or the default profile.</p>
        ) : (
          <ul className="divide-y divide-border">
            {a.devices.map((d) => (
              <li key={d.device_id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
                <span className="min-w-0">
                  <Link to={`/devices/${d.device_id}?tab=restrictions`} className="font-mono text-[12.5px] font-medium text-link hover:underline">
                    {d.hostname}
                  </Link>
                  <PcUserLine user={d.user_name} />
                  <span className="block text-xs text-subtle">{placeText(d.branch_name, d.room_name)}</span>
                </span>
                <ProfilePicker
                  profiles={a.profiles}
                  busy={assign.isPending}
                  label={`Profile for ${d.hostname}`}
                  value={d.profile_id}
                  inherited="its room's profile"
                  disabled={!d.can_assign}
                  onChange={(v) => assign.mutate({ target: 'device', target_id: d.device_id, profile_id: v })}
                />
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}

// ---- Compliance -------------------------------------------------------------------------------------------------

function problemSettings(item: ComplianceItem): [string, string][] {
  return Object.entries(item.settings)
    .filter(([, s]) => s.state !== 'ok' && s.state !== 'report_only' && s.state !== 'off')
    .map(([k, s]) => [k, s.state])
}

function ComplianceTab({ summary }: { summary: RestrictionsSummary | undefined }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const { can } = useAuth()
  const [params, setParams] = useSearchParams()
  const catalog = summary?.catalog
  const filters: ComplianceQuery = {
    state: params.get('state') ?? undefined,
    branch_id: params.get('branch_id') ? Number(params.get('branch_id')) : undefined,
    room_id: params.get('room_id') ? Number(params.get('room_id')) : undefined,
    profile_id: params.get('profile_id') ? Number(params.get('profile_id')) : undefined,
    setting: params.get('setting') ?? undefined,
  }
  const q = useQuery({
    queryKey: ['restrictions', 'compliance', filters],
    queryFn: () => restrictionsApi.compliance(filters),
    refetchInterval: 60_000,
  })
  const all = useQuery({ queryKey: ['restrictions', 'compliance', {}], queryFn: () => restrictionsApi.compliance({}) })
  const profiles = useQuery({ queryKey: ['restrictions', 'profiles'], queryFn: restrictionsApi.profiles })
  const [applying, setApplying] = useState(false)
  const now = useNow()

  function update(next: Record<string, string | null>) {
    const p = new URLSearchParams(window.location.search)
    for (const [k, v] of Object.entries(next)) {
      if (v === null || v === '') p.delete(k)
      else p.set(k, v)
    }
    setParams(p, { replace: true })
  }

  const places = useMemo(() => {
    const branches = new Map<number, string>()
    const rooms = new Map<number, { name: string; branch: number | null }>()
    for (const i of all.data?.items ?? []) {
      if (i.branch_id !== null && i.branch_name) branches.set(i.branch_id, i.branch_name)
      if (i.room_id !== null && i.room_name) rooms.set(i.room_id, { name: `${i.branch_name} → ${i.room_name}`, branch: i.branch_id })
    }
    return {
      branches: [...branches.entries()].sort((a, b) => a[1].localeCompare(b[1])),
      rooms: [...rooms.entries()]
        .filter(([, r]) => !filters.branch_id || r.branch === filters.branch_id)
        .sort((a, b) => a[1].name.localeCompare(b[1].name)),
    }
  }, [all.data, filters.branch_id])

  const items = q.data?.items
  const manageable = (items ?? []).filter((i) => i.can_manage && i.state !== 'not_reported')
  const apply = useMutation({
    mutationFn: () => restrictionsApi.apply({ device_ids: manageable.map((i) => i.device_id) }),
    onSuccess: (job) => {
      setApplying(false)
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(`Sent to ${job.counts.total} ${job.counts.total === 1 ? 'PC' : 'PCs'}`)
      navigate(jobPath(job.id))
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  const t = all.data?.totals

  const cols: Column<ComplianceItem>[] = [
    {
      key: 'host',
      header: 'Device',
      sort: (i) => i.hostname,
      sticky: true,
      cell: (i) => (
        <span className="flex flex-col">
          <Link
            to={`/devices/${i.device_id}?tab=restrictions`}
            className="font-mono text-[12.5px] font-medium text-text hover:underline"
            onClick={(e) => e.stopPropagation()}
          >
            {i.hostname}
          </Link>
          <PcUserLine user={i.user_name} />
          {i.alias ? <span className="text-xs text-subtle">{i.alias}</span> : null}
        </span>
      ),
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (i) => placeText(i.branch_name, i.room_name),
      hideBelow: 'md',
      cell: (i) => <span className="text-muted">{placeText(i.branch_name, i.room_name)}</span>,
    },
    {
      key: 'profile',
      header: 'Profile',
      sort: (i) => i.profile,
      hideBelow: 'lg',
      cell: (i) => (
        <span className="flex flex-col">
          <span className="text-text">{i.profile ?? '—'}</span>
          <span className="text-xs text-subtle">{SOURCE_LABEL[i.profile_source] ?? i.profile_source}</span>
        </span>
      ),
    },
    {
      key: 'state',
      header: 'State',
      sort: (i) => DEVICE_STATE_FILTERS.indexOf(i.state),
      cell: (i) => (
        <Tooltip content={deviceStateView[i.state].help}>
          <span className="inline-flex">
            <StatusBadge status={deviceStateView[i.state]} />
          </span>
        </Tooltip>
      ),
    },
    {
      key: 'settings',
      header: 'Settings',
      className: 'min-w-48 whitespace-normal',
      cell: (i) => {
        if (filters.setting) {
          const s = i.settings[filters.setting]
          if (!s) return <span className="text-subtle">Not reported</span>
          return (
            <span className="flex flex-wrap items-center gap-1.5">
              <StatusBadge status={settingStateView[s.state] ?? { kind: 'unknown', label: s.state }} />
              <span className="text-xs text-muted">
                {valueLabel(catalog, filters.setting, s.actual)} (needs {valueLabel(catalog, filters.setting, s.required)})
              </span>
            </span>
          )
        }
        const bad = problemSettings(i)
        if (i.state === 'not_reported') return <span className="text-subtle">Agent {i.agent_version ?? '?'}: needs 0.3.0</span>
        if (bad.length === 0) return <span className="text-subtle">{i.unlocks ? `${i.unlocks} unlocked` : 'All as required'}</span>
        return (
          <span className="flex flex-wrap gap-1">
            {bad.map(([k, st]) => (
              <StatusBadge
                key={k}
                status={{ kind: settingStateView[st as keyof typeof settingStateView]?.kind ?? 'unknown', label: `${settingLabel(catalog, k)}: ${settingStateView[st as keyof typeof settingStateView]?.label ?? st}` }}
              />
            ))}
          </span>
        )
      },
    },
    {
      key: 'checked',
      header: 'Last checked',
      sort: (i) => i.checked_at,
      hideBelow: 'sm',
      cell: (i) =>
        i.checked_at ? (
          <span className="flex flex-col">
            <span className="text-muted" title={absoluteTime(i.checked_at)}>
              {relativeTime(i.checked_at, now)}
            </span>
            {i.silent_since ? (
              <span className="text-xs text-crit">No report since then</span>
            ) : !i.policy_current ? (
              <span className="text-xs text-warn">New policy waiting</span>
            ) : null}
          </span>
        ) : (
          <span className="text-subtle">Never</span>
        ),
    },
  ]

  const stateOptions: string[] = filters.setting ? SETTING_STATE_FILTERS : DEVICE_STATE_FILTERS
  return (
    <div className="flex flex-col gap-4">
      {t ? (
        <div className="flex flex-wrap gap-2" aria-label="Compliance totals">
          <span className="text-sm text-text">{compliantText(t)}</span>
          {DEVICE_STATE_FILTERS.filter((k) => (t[k] ?? 0) > 0).map((k) => (
            <button
              key={k}
              type="button"
              className="rounded-sm"
              onClick={() => update({ state: k, setting: null })}
              aria-label={`Show ${deviceStateView[k].label}: ${t[k]}`}
            >
              <StatusBadge status={{ kind: deviceStateView[k].kind, label: `${t[k]} ${deviceStateView[k].label.toLowerCase()}` }} />
            </button>
          ))}
        </div>
      ) : null}
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <NativeSelect
            aria-label="Setting"
            className="w-48"
            value={filters.setting ?? ''}
            onChange={(e) => update({ setting: e.target.value, state: null })}
          >
            <option value="">All settings</option>
            {(catalog ?? []).map((c) => (
              <option key={c.key} value={c.key}>
                {c.label}
              </option>
            ))}
          </NativeSelect>
          <NativeSelect aria-label="State" className="w-48" value={filters.state ?? ''} onChange={(e) => update({ state: e.target.value })}>
            <option value="">Any state</option>
            {stateOptions.map((s) => (
              <option key={s} value={s}>
                {filters.setting
                  ? settingStateView[s as keyof typeof settingStateView].label
                  : deviceStateView[s as keyof typeof deviceStateView].label}
              </option>
            ))}
          </NativeSelect>
          <NativeSelect
            aria-label="Branch"
            className="w-44"
            value={filters.branch_id ?? ''}
            onChange={(e) => update({ branch_id: e.target.value, room_id: null })}
          >
            <option value="">All branches</option>
            {places.branches.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </NativeSelect>
          <NativeSelect aria-label="Room" className="w-52" value={filters.room_id ?? ''} onChange={(e) => update({ room_id: e.target.value })}>
            <option value="">All rooms</option>
            {places.rooms.map(([id, r]) => (
              <option key={id} value={id}>
                {r.name}
              </option>
            ))}
          </NativeSelect>
          <NativeSelect
            aria-label="Profile"
            className="w-52"
            value={filters.profile_id ?? ''}
            onChange={(e) => update({ profile_id: e.target.value })}
          >
            <option value="">All profiles</option>
            {(profiles.data?.items ?? []).map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </NativeSelect>
          <div className="ml-auto flex items-center gap-2">
            <Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            {can('restrictions.assign') && manageable.length > 0 ? (
              <Button icon={<RefreshCw />} onClick={() => setApplying(true)}>
                Apply now
              </Button>
            ) : null}
          </div>
        </div>
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Restriction compliance"
            rows={items}
            loading={q.isLoading}
            columns={cols}
            rowKey={(i) => i.device_id}
            rowLinked
            onRowClick={(i) => navigate(`/devices/${i.device_id}?tab=restrictions`)}
            initialSort={{ key: 'state', dir: 'asc' }}
            empty={
              <EmptyState icon={<ShieldCheck />} title="No PCs match these filters">
                Restrictions apply to approved PCs and servers with the Orbit agent.
              </EmptyState>
            }
          />
        )}
      </Card>
      <ConfirmDialog
        open={applying}
        onOpenChange={setApplying}
        title={`Apply restrictions now on ${manageable.length} ${manageable.length === 1 ? 'PC' : 'PCs'}?`}
        body="Each PC that is online fetches and applies its policy at once; the others do it at their next start. Stricter changes on Trading PCs still wait for the change window."
        confirmLabel="Apply now"
        loading={apply.isPending}
        onConfirm={() => apply.mutate()}
      />
    </div>
  )
}

// ---- Unlocks -----------------------------------------------------------------------------------------------------

function UnlocksTab() {
  const active = useQuery({
    queryKey: ['restrictions', 'unlocks', 'active'],
    queryFn: () => restrictionsApi.unlocks('active'),
    refetchInterval: 60_000,
  })
  const history = useQuery({ queryKey: ['restrictions', 'unlocks', 'history'], queryFn: () => restrictionsApi.unlocks('history') })
  const qc = useQueryClient()
  const toast = useToast()
  const now = useNow()
  const [ending, setEnding] = useState<Unlock | null>(null)
  const end = useMutation({
    mutationFn: (u: Unlock) => restrictionsApi.endUnlock(u.device_id, u.id),
    onSuccess: (u) => {
      setEnding(null)
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success(`${u.setting_label} is locked again on ${u.hostname}`)
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  const base: Column<Unlock>[] = [
    {
      key: 'host',
      header: 'Device',
      sort: (u) => u.hostname,
      cell: (u) => (
        <span className="flex flex-col">
          <Link to={`/devices/${u.device_id}?tab=restrictions`} className="font-mono text-[12.5px] font-medium text-text hover:underline">
            {u.hostname}
          </Link>
          <PcUserLine user={u.user_name} />
          <span className="text-xs text-subtle">{placeText(u.branch_name, u.room_name)}</span>
        </span>
      ),
    },
    { key: 'setting', header: 'Setting', sort: (u) => u.setting_label, cell: (u) => u.setting_label },
    {
      key: 'reason',
      header: 'Why',
      className: 'min-w-48 whitespace-normal',
      hideBelow: 'md',
      cell: (u) => (
        <span className="flex flex-col">
          <span className="text-text">{u.reason}</span>
          <span className="text-xs text-subtle">by {u.created_by}</span>
        </span>
      ),
    },
  ]
  const activeCols: Column<Unlock>[] = [
    ...base,
    {
      key: 'until',
      header: 'Until',
      sort: (u) => u.until,
      cell: (u) => (
        <span className="flex flex-col">
          <span className="text-text">{isAlways(u.until) ? 'Always' : absoluteTime(u.until)}</span>
          <span className="text-xs text-subtle">{isAlways(u.until) ? 'until ended' : countdown(u.until, now)}</span>
        </span>
      ),
    },
    {
      key: 'end',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (u) =>
        u.can_end ? (
          <Button size="sm" onClick={() => setEnding(u)}>
            End now
          </Button>
        ) : null,
    },
  ]
  const historyCols: Column<Unlock>[] = [
    ...base,
    {
      key: 'when',
      header: 'When',
      sort: (u) => u.starts_at,
      cell: (u) => (
        <span className="flex flex-col">
          <span className="text-text">{absoluteTime(u.starts_at)}</span>
          <span className="text-xs text-subtle">
            {u.ended_at ? `ended early ${absoluteTime(u.ended_at)} by ${u.ended_by}` : isAlways(u.until) ? 'always' : `until ${absoluteTime(u.until)}`}
          </span>
        </span>
      ),
    },
  ]
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="Unlocked now" description="Each ends on the PC's own clock, even when the PC is offline." />
        {active.isError ? (
          <ErrorState error={active.error} onRetry={() => void active.refetch()} />
        ) : (
          <DataTable
            caption="Active unlocks"
            rows={active.data?.items}
            loading={active.isLoading}
            columns={activeCols}
            rowKey={(u) => u.id}
            initialSort={{ key: 'until', dir: 'asc' }}
            empty={<EmptyState title="Nothing is unlocked">Unlock a setting for a time from the PC's page.</EmptyState>}
          />
        )}
      </Card>
      <Card>
        <CardHeader title="History" description="Who unlocked what, when, why and for how long (also in the compliance report)." />
        {history.isError ? (
          <ErrorState error={history.error} onRetry={() => void history.refetch()} />
        ) : (
          <DataTable
            caption="Earlier unlocks"
            rows={history.data?.items}
            loading={history.isLoading}
            columns={historyCols}
            rowKey={(u) => u.id}
            initialSort={{ key: 'when', dir: 'desc' }}
            empty={<EmptyState title="No earlier unlocks" />}
          />
        )}
      </Card>
      <ConfirmDialog
        open={ending !== null}
        onOpenChange={(v) => !v && setEnding(null)}
        title={ending ? `End the ${ending.setting_label} unlock on ${ending.hostname}?` : ''}
        body="The setting is locked again: at once when the PC is online, else at its next check."
        confirmLabel="End unlock"
        loading={end.isPending}
        onConfirm={() => ending && end.mutate(ending)}
      />
    </div>
  )
}

// ---- Blocked activity -------------------------------------------------------------------------------------------

function BlockedTab() {
  const [days, setDays] = useState(30)
  // The Export button starts on this period.
  useExportFilters('restrictions', { days })
  const q = useQuery({ queryKey: ['restrictions', 'blocked', days], queryFn: () => restrictionsApi.blocked({ days }) })
  const cols: Column<Blocked>[] = [
    {
      key: 'at',
      header: 'When',
      sort: (b) => b.at,
      cell: (b) => (
        <Tooltip content={absoluteTime(b.at)}>
          <span className="text-muted">{relativeTime(b.at)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'host',
      header: 'Device',
      sort: (b) => b.hostname,
      cell: (b) => (
        <span className="flex flex-col">
          <Link to={`/devices/${b.device_id}?tab=restrictions`} className="font-mono text-[12.5px] font-medium text-text hover:underline">
            {b.hostname}
          </Link>
          <PcUserLine user={b.user_name} />
          <span className="text-xs text-subtle">{placeText(b.branch_name, b.room_name)}</span>
        </span>
      ),
    },
    { key: 'what', header: 'What', sort: (b) => b.what, className: 'whitespace-normal', cell: (b) => <span className="text-text">{b.what}</span> },
    { key: 'setting', header: 'Setting', sort: (b) => b.setting_label, hideBelow: 'sm', cell: (b) => b.setting_label },
    {
      key: 'result',
      header: 'Result',
      sort: (b) => (b.would ? 1 : 0),
      cell: (b) => (
        <StatusBadge status={b.would ? { kind: 'info', label: 'Would be blocked' } : { kind: 'warn', label: 'Blocked' }} />
      ),
    },
  ]
  return (
    <Card>
      <CardHeader
        title="Blocked activity"
        description="USB drives and programs the PCs blocked; in report mode what they would have blocked."
        actions={
          <NativeSelect aria-label="Period" className="w-36" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[7, 30, 90].map((d) => (
              <option key={d} value={d}>
                Last {d} days
              </option>
            ))}
          </NativeSelect>
        }
      />
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <DataTable
          caption="Blocked activity"
          rows={q.data?.items}
          loading={q.isLoading}
          columns={cols}
          rowKey={(b) => b.id}
          initialSort={{ key: 'at', dir: 'desc' }}
          empty={
            <EmptyState icon={<ShieldBan />} title="Nothing blocked">
              Nothing was blocked in this period.
            </EmptyState>
          }
        />
      )}
    </Card>
  )
}

// ---- pause and rules (super admins) --------------------------------------------------------------------------

function PauseDialog({ paused, onClose }: { paused: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reasonError = !paused && touched && reason.trim().length < 3 ? 'Say why (at least 3 characters)' : null
  const go = useMutation({
    mutationFn: () => restrictionsApi.pause({ on: !paused, reason: reason.trim() }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success(
        r.paused.on
          ? `Paused: sent to ${r.devices} online ${r.devices === 1 ? 'PC' : 'PCs'} now, the others within 15 minutes`
          : 'Pause ended: the profiles apply again at each PC\'s next check',
      )
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={paused ? 'End the emergency pause?' : 'Pause every restriction on every PC?'}
      description={
        paused
          ? 'Each PC takes its profile again at its next check (within 15 minutes). Stricter changes on Trading PCs wait for the change window.'
          : 'Every PC puts back what it had before Orbit changed it: USB, downloads, copy-paste... Online PCs at once, the others within 15 minutes.'
      }
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant={paused ? 'primary' : 'danger-solid'}
            loading={go.isPending}
            onClick={() => {
              setTouched(true)
              if (paused || reason.trim().length >= 3) go.mutate()
            }}
          >
            {paused ? 'End pause' : 'Pause everything'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        {!paused ? (
          <Field label="Reason" error={reasonError} help="Kept in the audit log.">
            {(p) => (
              <textarea
                {...p}
                className={textareaCls}
                value={reason}
                maxLength={500}
                placeholder="e.g. The trading app cannot read its licence dongle"
                onChange={(e) => setReason(e.target.value)}
                onBlur={() => setTouched(true)}
              />
            )}
          </Field>
        ) : null}
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

const UNLOCK_LIMITS = [30, 60, 120, 240, 480, 720, 1440]

function RulesDialog({ s, onClose }: { s: RestrictionsSummary; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [win, setWin] = useState<ChangeWindow>(s.window)
  const [limit, setLimit] = useState(s.unlock_max_minutes)
  const [neverText, setNeverText] = useState((s.never_block ?? []).join('\n'))
  const [error, setError] = useState<string | null>(null)
  const go = useMutation({
    mutationFn: () => restrictionsApi.settings({ window: win, unlock_max_minutes: limit, never_block: parseSiteText(neverText) }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success('Rules saved')
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })
  const limits = UNLOCK_LIMITS.includes(limit) ? UNLOCK_LIMITS : [...UNLOCK_LIMITS, limit].sort((a, b) => a - b)
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title="Restriction rules"
      description="The change window for Trading PCs and the longest unlock."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            onClick={() => {
              const bad = siteListError(neverText) ?? (parseSiteText(neverText).length > 50 ? 'Never-block sites: at most 50' : null)
              setError(bad)
              if (!bad) go.mutate()
            }}
            loading={go.isPending}
          >
            Save rules
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Window starts (India time)">
            {(p) => <Input {...p} type="time" value={win.start} onChange={(e) => setWin({ ...win, start: e.target.value })} />}
          </Field>
          <Field label="Window ends">
            {(p) => <Input {...p} type="time" value={win.end} onChange={(e) => setWin({ ...win, end: e.target.value })} />}
          </Field>
        </div>
        <Checkbox
          checked={win.weekends}
          onCheckedChange={(v) => setWin({ ...win, weekends: v })}
          label="Saturdays and Sundays are open all day"
        />
        <p className="text-xs text-subtle">
          Also while any segment the office trades is open (MCX until 23:30, 23:55 from November to March), stricter changes on Trading PCs wait. Loosening
          (an unlock, report only, off) goes at once.
        </p>
        <Field label="Longest unlock">
          {(p) => (
            <NativeSelect {...p} value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
              {limits.map((m) => (
                <option key={m} value={m}>
                  {m < 60 ? `${m} minutes` : `${m / 60} ${m === 60 ? 'hour' : 'hours'}`}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <SiteListEditor
          label="Never-block sites"
          text={neverText}
          onChange={setNeverText}
          max={50}
          help="Broker and exchange portals that no website list can block, on every PC. Orbit itself is always included."
        />
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
