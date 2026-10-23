// A checkbox list of Windows PCs with PC Helper: Admin > Dashboard PCs "Add PCs" and the staff dialog's "Their PC(s)"
// (request 152).
/** A checkbox list of Windows PCs with PC Helper (also used by the staff dialog's "Their PC(s)"). */
export function PcPicker({
  rows,
  picked,
  onChange,
  loading,
}: {
  rows: { id: number; hostname: string; primary_ip: string | null }[]
  picked: Set<number>
  onChange: (next: Set<number>) => void
  loading?: boolean
}) {
  if (loading) return <p className="text-sm text-muted">Loading PCs…</p>
  if (rows.length === 0) return <p className="text-sm text-muted">No Windows PCs with PC Helper match.</p>
  return (
    <ul className="max-h-72 overflow-y-auto rounded-md border border-border" aria-label="PCs">
      {rows.map((c) => (
        <li key={c.id} className="border-b border-border last:border-b-0">
          <label className="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm hover:bg-surface-2">
            <input
              type="checkbox"
              className="size-4 accent-[var(--color-primary,currentColor)]"
              checked={picked.has(c.id)}
              onChange={(e) => {
                const n = new Set(picked)
                if (e.target.checked) n.add(c.id)
                else n.delete(c.id)
                onChange(n)
              }}
            />
            <span className="min-w-0 flex-1 truncate">{c.hostname}</span>
            <span className="font-mono text-xs text-muted">{c.primary_ip ?? ''}</span>
          </label>
        </li>
      ))}
    </ul>
  )
}
