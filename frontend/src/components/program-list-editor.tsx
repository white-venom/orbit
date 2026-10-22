// Which programs Remote tools / Cloud drives block (request 143): a checklist of the built-in programs (all ticked by
// default, "Select all / none", a count) and the admin's own programs (a name and an .exe file name, with a remove
// button). Used in the profile editor and the per-PC exception. Read-only when `readOnly` (staff without the right).
import { useState } from 'react'
import { Plus, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input } from '@/components/ui/form'
import {
  CUSTOM_MAX,
  customProgramProblem,
  itemsFor,
  programCountText,
  tickedPrograms,
  type CatalogProgram,
  type CustomProgram,
} from '@/lib/restrictions'

export function ProgramListEditor({
  label,
  programs,
  items,
  custom,
  onChange,
  maxCustom = CUSTOM_MAX,
  readOnly = false,
}: {
  label: string
  programs: CatalogProgram[]
  items: string[] | null | undefined
  custom: CustomProgram[] | undefined
  onChange: (items: string[] | null, custom: CustomProgram[]) => void
  maxCustom?: number
  readOnly?: boolean
}) {
  const ticked = tickedPrograms(programs, items)
  const own = custom ?? []
  const [name, setName] = useState('')
  const [exe, setExe] = useState('')
  const [touched, setTouched] = useState(false)
  const problem = touched && (name || exe) ? customProgramProblem(name, exe, own) : null
  const groups = programs.reduce<{ group: string; label: string; items: CatalogProgram[] }[]>((acc, p) => {
    const g = acc.find((x) => x.group === p.group)
    if (g) g.items.push(p)
    else acc.push({ group: p.group, label: p.group_label, items: [p] })
    return acc
  }, [])
  const setTicked = (keys: string[]) => onChange(itemsFor(programs, keys), own)
  const toggle = (key: string, on: boolean) => setTicked(on ? [...ticked, key] : ticked.filter((k) => k !== key))
  function add() {
    setTouched(true)
    if (customProgramProblem(name, exe, own)) return
    onChange(items ?? null, [...own, { name: name.trim().replace(/\s+/g, ' '), exe: exe.trim() }])
    setName('')
    setExe('')
    setTouched(false)
  }

  return (
    <section className="flex basis-full flex-col gap-3 rounded-md border border-border p-3" aria-label={label}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex flex-col">
          <span className="text-sm font-medium text-text">{label}</span>
          <span className="text-xs text-subtle" data-testid="program-count">
            {programCountText(programs, items, own).replace(/^./, (c) => c.toUpperCase())}
          </span>
        </span>
        {readOnly ? null : (
          <span className="flex gap-2">
            <Button size="sm" onClick={() => setTicked(programs.map((p) => p.key))} disabled={ticked.length === programs.length}>
              Select all
            </Button>
            <Button size="sm" onClick={() => setTicked([])} disabled={ticked.length === 0}>
              Select none
            </Button>
          </span>
        )}
      </div>
      {groups.map((g) => (
        <fieldset key={g.group} className="flex flex-col gap-2">
          {groups.length > 1 ? <legend className="mb-1 text-xs font-medium uppercase tracking-wide text-subtle">{g.label}</legend> : null}
          <div className="grid grid-cols-1 gap-x-4 gap-y-2 min-[420px]:grid-cols-2 lg:grid-cols-3">
            {g.items.map((p) => (
              <Checkbox
                key={p.key}
                label={p.label}
                checked={ticked.includes(p.key)}
                disabled={readOnly}
                onCheckedChange={(v) => toggle(p.key, v)}
              />
            ))}
          </div>
        </fieldset>
      ))}
      <div className="flex flex-col gap-2 border-t border-border pt-3">
        <span className="text-sm font-medium text-text">Your own programs</span>
        {own.length ? (
          <ul className="flex flex-col divide-y divide-border rounded-md border border-border bg-surface">
            {own.map((c) => (
              <li key={c.exe.toLowerCase()} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
                <span className="min-w-0">
                  <span className="block truncate text-sm text-text">{c.name}</span>
                  <span className="block truncate font-mono text-xs text-subtle">{c.exe}</span>
                </span>
                {readOnly ? null : (
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    aria-label={`Remove ${c.name}`}
                    onClick={() => onChange(items ?? null, own.filter((x) => x !== c))}
                  >
                    <X aria-hidden />
                  </Button>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-subtle">None. Add a program that is not on the list above by its .exe file name.</p>
        )}
        {readOnly ? null : own.length >= maxCustom ? (
          <p className="text-xs text-subtle">At most {maxCustom} programs of your own.</p>
        ) : (
          <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
            <Field label="Program name" className="min-w-0 flex-1">
              {(p) => <Input {...p} value={name} maxLength={64} placeholder="e.g. Office VPN tool" onChange={(e) => setName(e.target.value)} />}
            </Field>
            <Field label=".exe file name" className="min-w-0 flex-1" error={problem} help="The file name only, e.g. tool.exe. Renamed copies are found too.">
              {(p) => (
                <Input
                  {...p}
                  value={exe}
                  maxLength={64}
                  spellCheck={false}
                  className="font-mono"
                  placeholder="tool.exe"
                  onChange={(e) => setExe(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      add()
                    }
                  }}
                />
              )}
            </Field>
            <Button icon={<Plus aria-hidden />} onClick={add} className="sm:mt-6">
              Add a program
            </Button>
          </div>
        )}
      </div>
    </section>
  )
}
