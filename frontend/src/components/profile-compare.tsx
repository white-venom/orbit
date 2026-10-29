// Control → Restrictions → Profiles → Compare (request 174, 29 Oct 2026): every profile side by side, one row per
// setting, in plain words and colours (allowed / limited / blocked), so anyone can see what a profile does. Pick the
// profiles to compare, show only the rows that differ, search a setting; each setting explains itself on hover.
// Read-only: editing stays on the profile cards.
import { useMemo, useState } from 'react'
import { Info, Search } from 'lucide-react'
import {
  differingKeys,
  MODE_LABEL,
  programListText,
  valueLabel,
  valueTone,
  type CatalogSetting,
  type Profile,
  type ValueTone,
} from '@/lib/restrictions'
import { Checkbox, Input } from '@/components/ui/form'
import { Tooltip } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'

const TONE: Record<ValueTone, string> = {
  open: 'bg-ok-soft text-ok',
  limited: 'bg-warn-soft text-warn',
  blocked: 'bg-crit-soft text-crit',
  neutral: 'bg-surface-2 text-muted',
}
const TONE_WORD: Record<ValueTone, string> = { open: 'Allowed', limited: 'Limited', blocked: 'Blocked', neutral: 'Not set' }

function Cell({ catalog, c, p }: { catalog: CatalogSetting[]; c: CatalogSetting; p: Profile }) {
  const s = p.settings[c.key]
  const tone = valueTone(c.key, s)
  const text = !s || s.mode === 'off' ? 'Not set' : valueLabel(catalog, c.key, s.value)
  const progs = c.programs?.length && s && s.mode !== 'off' && s.value === 'blocked' ? programListText(c.programs, s.items, s.custom) : null
  const ssids = c.key === 'wifi_office_only' && s?.value === 'on' && s.ssids.length ? s.ssids.join(', ') : null
  return (
    <td className="px-3 py-2 align-top">
      <span className={cn('inline-block rounded-full px-2 py-0.5 text-[12.5px] leading-5', TONE[tone])} title={progs ?? undefined}>
        {text}
      </span>
      {ssids ? <span className="mt-0.5 block text-xs text-subtle">{ssids}</span> : null}
      {s && s.mode !== 'off' ? (
        <span className={cn('mt-0.5 block text-[11.5px]', s.mode === 'enforce' ? 'font-medium text-text' : 'text-subtle')}>{MODE_LABEL[s.mode]}</span>
      ) : null}
    </td>
  )
}

export function ProfileCompare({ catalog, profiles }: { catalog: CatalogSetting[]; profiles: Profile[] }) {
  // Profiles nobody uses and test profiles start unticked when others are in use: the table opens on what matters.
  const [shown, setShown] = useState<Set<number>>(() => {
    const used = profiles.filter((p) => p.used_by.length > 0 || p.devices > 0)
    return new Set((used.length >= 2 ? used : profiles).map((p) => p.id))
  })
  const [onlyDiff, setOnlyDiff] = useState(false)
  const [q, setQ] = useState('')
  const picked = profiles.filter((p) => shown.has(p.id))
  const differ = useMemo(() => differingKeys(catalog, picked), [catalog, picked])
  const needle = q.trim().toLowerCase()
  const rows = catalog.filter(
    (c) => (!onlyDiff || differ.has(c.key)) && (!needle || c.label.toLowerCase().includes(needle) || c.help.toLowerCase().includes(needle)),
  )
  const toggle = (id: number, on: boolean) =>
    setShown((cur) => {
      const next = new Set(cur)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })
  const enforced = picked.some((p) => Object.values(p.settings).some((s) => s.mode === 'enforce'))

  return (
    <div className="flex flex-col gap-3" data-testid="profile-compare">
      <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface p-3">
        <p className="text-xs font-medium text-muted">Profiles to compare</p>
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
          {profiles.map((p) => (
            <Checkbox
              key={p.id}
              checked={shown.has(p.id)}
              onCheckedChange={(v) => toggle(p.id, v)}
              label={`${p.name}${p.used_by.length === 0 && p.devices === 0 ? ' (not used)' : ''}`}
            />
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1">
          <div className="relative w-full max-w-xs">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-subtle" aria-hidden />
            <Input aria-label="Search a setting" placeholder="Search a setting" className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <Checkbox checked={onlyDiff} onCheckedChange={setOnlyDiff} label={`Only settings that differ (${differ.size})`} />
          <span className="flex flex-wrap items-center gap-2 text-xs text-muted" aria-label="Colours">
            {(['open', 'limited', 'blocked'] as const).map((t) => (
              <span key={t} className={cn('rounded-full px-2 py-0.5', TONE[t])}>
                {TONE_WORD[t]}
              </span>
            ))}
          </span>
        </div>
      </div>
      {!enforced ? (
        <p className="rounded-lg border border-border bg-warn-soft px-3 py-2 text-sm">
          These profiles are <b>Report only</b>: nothing is blocked on a PC yet, Orbit only records what would be blocked.
        </p>
      ) : null}
      {picked.length === 0 ? (
        <p className="text-sm text-muted">Tick at least one profile.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-border bg-surface">
          <table className="w-full min-w-[720px] border-collapse text-sm" aria-label="Profiles compared">
            <thead>
              <tr className="bg-surface-2 text-left">
                <th scope="col" className="sticky left-0 z-10 bg-surface-2 px-3 py-2 font-medium">
                  Setting
                </th>
                {picked.map((p) => (
                  <th key={p.id} scope="col" className="min-w-[150px] px-3 py-2 align-top font-medium">
                    {p.name}
                    <span className="block text-xs font-normal text-muted">
                      {p.devices} {p.devices === 1 ? 'PC' : 'PCs'}
                      {p.used_by.length ? ` · ${p.used_by.join(', ')}` : ' · not used'}
                    </span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.key} className={cn('border-t border-border', differ.has(c.key) ? '' : 'text-muted')}>
                  <th scope="row" className="sticky left-0 z-10 bg-surface px-3 py-2 text-left align-top font-medium">
                    <span className="inline-flex items-center gap-1">
                      {c.label}
                      {c.help ? (
                        <Tooltip content={c.help}>
                          <button type="button" className="text-subtle hover:text-text" aria-label={`About ${c.label}: ${c.help}`}>
                            <Info className="size-3.5" aria-hidden />
                          </button>
                        </Tooltip>
                      ) : null}
                    </span>
                    {c.rdp_only ? <span className="block text-[11.5px] font-normal text-subtle">RDP sessions</span> : null}
                  </th>
                  {picked.map((p) => (
                    <Cell key={p.id} catalog={catalog} c={c} p={p} />
                  ))}
                </tr>
              ))}
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={picked.length + 1} className="px-3 py-4 text-center text-sm text-muted">
                    {onlyDiff ? 'The ticked profiles are the same in every setting.' : 'No setting matches the search.'}
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
