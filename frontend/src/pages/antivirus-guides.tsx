// Admin > Antivirus guides (request 139; layout request 168): pick the antivirus on the PC, then follow its steps to
// add Orbit's folders to its trusted list. A product list on the left, the chosen guide on the right; the Orbit-side
// walkthrough (video + screenshots) is a closed section at the bottom.
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Search, ShieldAlert } from 'lucide-react'
import { guideMatches, guideState, pickGuide, useAntivirusGuides } from '@/lib/antivirus'
import { GuideBody } from '@/components/antivirus-notice'
import { OrbitFlowSection } from '@/components/antivirus-orbit-flow'
import { CollapsibleSection } from '@/components/ui/collapsible-section'
import { Input } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusText } from '@/components/ui/status'
import { cn } from '@/lib/utils'

export function AntivirusGuidesPage() {
  const q = useAntivirusGuides()
  const [params, setParams] = useSearchParams()
  const [search, setSearch] = useState('')
  const list = (q.data?.guides ?? []).filter((g) => guideMatches(g, search))
  const current = pickGuide(list, params.get('product'))
  const choose = (id: string) => {
    const next = new URLSearchParams(params)
    next.set('product', id)
    setParams(next, { replace: true })
  }

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="Antivirus guides"
        description="Another antivirus can block PC Helper. Pick the one on the PC and add Orbit's folders to its trusted list."
      />

      {q.data ? (
        <div className="flex items-start gap-3 rounded-lg border border-warn bg-warn-soft p-3 text-sm">
          <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="font-medium">What an antivirus may affect</h2>
            <ul className="grid gap-x-6 gap-y-0.5 sm:grid-cols-2">
              {q.data.may_affect.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}

      {q.isLoading ? <Skeleton className="h-64 w-full" /> : null}
      {q.isError ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}

      {q.data ? (
        <div className="grid items-start gap-4 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <aside className="flex flex-col gap-2 rounded-lg border border-border bg-surface p-2 lg:sticky lg:top-4">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-subtle" aria-hidden />
              <Input
                aria-label="Search antivirus guides"
                placeholder="Search a product"
                className="pl-8"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
            {list.length === 0 ? (
              <EmptyState title="No guide matches" />
            ) : (
              <ul className="flex flex-wrap gap-1 lg:flex-col lg:flex-nowrap" aria-label="Antivirus products">
                {list.map((g) => {
                  const on = current?.id === g.id
                  return (
                    <li key={g.id} className="min-w-0">
                      <button
                        type="button"
                        aria-current={on ? 'true' : undefined}
                        onClick={() => choose(g.id)}
                        className={cn(
                          'flex w-full min-w-0 flex-col items-start gap-0.5 rounded-md border px-2.5 py-1.5 text-left transition-colors',
                          on ? 'border-border-strong bg-surface-2' : 'border-transparent hover:bg-surface-2',
                        )}
                      >
                        <span className="truncate text-sm font-medium">{g.name}</span>
                        <StatusText status={guideState(g)} className="text-xs" />
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </aside>

          {current ? (
            <article className="flex min-w-0 flex-col gap-4 rounded-lg border border-border bg-surface p-4" aria-labelledby="av-guide-h">
              <header className="flex flex-wrap items-center justify-between gap-2">
                <h2 id="av-guide-h" className="text-lg font-semibold">
                  {current.name}
                </h2>
                <StatusText status={guideState(current)} />
              </header>
              <GuideBody key={current.id} g={current} />
            </article>
          ) : null}
        </div>
      ) : null}

      <CollapsibleSection
        id="av-guides-orbit-flow"
        title="How it looks in Orbit"
        description="A short video and 8 screenshots: from the Devices list to the antivirus notice and Update to latest."
      >
        <OrbitFlowSection bare />
      </CollapsibleSection>
    </div>
  )
}
