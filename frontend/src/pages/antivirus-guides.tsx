// Admin > Antivirus guides (request 139): the steps to add Orbit to each antivirus product's trusted list.
import { useState } from 'react'
import { Search } from 'lucide-react'
import { guideMatches, useAntivirusGuides } from '@/lib/antivirus'
import { GuideBody } from '@/components/antivirus-notice'
import { OrbitFlowSection } from '@/components/antivirus-orbit-flow'
import { Input } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'

export function AntivirusGuidesPage() {
  const q = useAntivirusGuides()
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const list = (q.data?.guides ?? []).filter((g) => guideMatches(g, search))
  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="Antivirus guides"
        description="Another antivirus can block PC Helper. Add Orbit's folders to its trusted list."
      />
      <OrbitFlowSection />
      {q.data ? (
        <div className="rounded-lg border border-border bg-surface p-3 text-sm">
          <h2 className="mb-1 font-medium">What an antivirus may affect</h2>
          <ul className="list-disc space-y-0.5 pl-5">
            {q.data.may_affect.map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="relative max-w-sm">
        <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-subtle" aria-hidden />
        <Input
          aria-label="Search antivirus guides"
          placeholder="Search a product"
          className="pl-8"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {q.isLoading ? <Skeleton className="h-40 w-full" /> : null}
      {q.isError ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && list.length === 0 ? <EmptyState title="No guide matches" /> : null}
      <div className="flex flex-col gap-2">
        {list.map((g) => {
          const isOpen = open === g.id || (search.trim() !== '' && list.length === 1)
          return (
            <section key={g.id} className="rounded-lg border border-border bg-surface">
              <h2>
                <button
                  type="button"
                  className="flex w-full items-center justify-between px-3 py-2 text-left text-base font-medium"
                  aria-expanded={isOpen}
                  onClick={() => setOpen(isOpen ? null : g.id)}
                >
                  {g.name}
                  <span className="text-sm font-normal text-subtle">{isOpen ? 'Hide' : 'Show steps'}</span>
                </button>
              </h2>
              {isOpen ? (
                <div className="border-t border-border p-3">
                  <GuideBody g={g} />
                </div>
              ) : null}
            </section>
          )
        })}
      </div>
    </div>
  )
}
