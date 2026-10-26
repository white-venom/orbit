// "Old PC Helper (N)" button on the Devices page and its dialog (request 167): a table of the PCs that run an older PC
// Helper than the one new installs get, an Update button per PC (the same dialog and rules as the device page's
// "Update to latest") and "Update all" at the head (one confirmation, then the online PCs one after another).
import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { History, Rocket } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { onlineStatus } from '@/lib/status'
import {
  canSeeOldHelpers,
  lastResult,
  oldHelpersApi,
  runUpdateAll,
  updatable,
  type BulkState,
  type OldHelperRow,
} from '@/lib/old-helpers'
import { updateConfirmed, updateToLatestApi, type UpdatePlan } from '@/lib/update-to-latest'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Banner } from '@/components/ui/feedback'
import { Field, Input } from '@/components/ui/form'
import { StatusText } from '@/components/ui/status'
import { PcUserLine } from '@/components/pc-name'
import { UpdateToLatestDialog } from '@/components/update-to-latest'

const QUERY_KEY = ['old-helpers']

/** The toolbar button. Nothing is shown without the rights, or when no PC runs an old PC Helper. */
export function OldHelpersButton() {
  const { can } = useAuth()
  const allowed = canSeeOldHelpers(can)
  const [open, setOpen] = useState(false)
  const q = useQuery({ queryKey: QUERY_KEY, queryFn: oldHelpersApi.list, enabled: allowed, staleTime: 30_000, refetchOnWindowFocus: false })
  const count = q.data?.items.length ?? 0
  if (!allowed || count === 0) return null
  return (
    <>
      <Button size="sm" variant="secondary" icon={<History />} className="max-sm:h-11" onClick={() => setOpen(true)}>
        Old PC Helper ({count})
      </Button>
      {open ? <OldHelpersDialog onClose={() => setOpen(false)} /> : null}
    </>
  )
}

function OldHelpersDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: QUERY_KEY, queryFn: oldHelpersApi.list, staleTime: 0 })
  const [row, setRow] = useState<{ r: OldHelperRow; plan: UpdatePlan } | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const [rowError, setRowError] = useState<string | null>(null)
  const [allOpen, setAllOpen] = useState(false)
  const items = q.data?.items ?? []
  const target = q.data?.target_version ?? null
  const ready = updatable(items)

  async function openRow(r: OldHelperRow) {
    setBusy(r.device_id)
    setRowError(null)
    try {
      const plan = await updateToLatestApi.plan(r.device_id)
      if (!plan.outdated) setRowError(`${r.hostname} already runs the latest PC Helper.`)
      else if (!plan.can_update) setRowError(`${r.hostname}: ${plan.blocker ?? 'it cannot be updated now'}`)
      else setRow({ r, plan })
    } catch (e) {
      setRowError(e instanceof Error ? e.message : 'Could not check this PC')
    } finally {
      setBusy(null)
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title="PCs with an old PC Helper"
      description={target ? `The latest PC Helper is ${target}. Windows PCs only.` : undefined}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      <div className="flex flex-col gap-3">
        {q.isLoading ? <p className="text-sm text-muted">Loading...</p> : null}
        {q.isError ? (
          <p role="alert" className="text-sm text-crit">
            Could not load the list.
          </p>
        ) : null}
        {q.data && items.length === 0 ? <Banner kind="ok" title="All PC Helpers are up to date" /> : null}
        {items.length > 0 ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-muted">
                {items.length} {items.length === 1 ? 'PC' : 'PCs'}, {ready.length} online now
              </p>
              <Button variant="primary" size="sm" icon={<Rocket />} disabled={ready.length === 0} onClick={() => setAllOpen(true)}>
                Update all
              </Button>
            </div>
            {rowError ? (
              <p role="alert" className="text-sm text-crit">
                {rowError}
              </p>
            ) : null}
            <div className="overflow-x-auto rounded-md border border-border">
              <table className="w-full min-w-[320px] text-left text-sm">
                <caption className="sr-only">PCs that run an older PC Helper than {target ?? 'the latest'}</caption>
                <thead className="bg-surface-2 text-xs text-muted">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">PC</th>
                    <th scope="col" className="px-3 py-2 font-medium">Version now</th>
                    <th scope="col" className="px-3 py-2 font-medium">Status</th>
                    <th scope="col" className="px-3 py-2 font-medium max-sm:hidden">Last update</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">
                      <span className="sr-only">Action</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((r) => {
                    const last = lastResult(r)
                    return (
                      <tr key={r.device_id} className="border-t border-border" data-testid="old-helper-row">
                        <td className="px-3 py-2">
                          <span className="block max-w-32 truncate font-mono text-[12.5px] font-medium sm:max-w-56" title={r.hostname}>
                            {r.hostname}
                          </span>
                          <PcUserLine user={r.user_name} />
                        </td>
                        <td className="px-3 py-2 tabular-nums">{r.current_version}</td>
                        <td className="px-3 py-2">
                          <StatusText status={r.online ? onlineStatus.online : onlineStatus.offline} />
                        </td>
                        <td className="px-3 py-2 text-xs text-muted max-sm:hidden">{last ?? '-'}</td>
                        <td className="px-3 py-2 text-right">
                          <Button
                            size="sm"
                            disabled={!r.online || !r.can_update}
                            loading={busy === r.device_id}
                            onClick={() => void openRow(r)}
                            title={!r.online ? 'Updates by itself when the PC is switched on' : undefined}
                          >
                            Update<span className="sr-only"> {r.hostname}</span>
                          </Button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
      </div>
      {row ? (
        <UpdateToLatestDialog
          d={{ id: row.r.device_id, hostname: row.r.hostname }}
          plan={row.plan}
          onClose={() => {
            setRow(null)
            void qc.invalidateQueries({ queryKey: QUERY_KEY })
          }}
        />
      ) : null}
      {allOpen ? (
        <UpdateAllDialog
          rows={ready}
          offline={items.length - ready.length}
          onClose={() => {
            setAllOpen(false)
            void qc.invalidateQueries({ queryKey: QUERY_KEY })
          }}
        />
      ) : null}
    </Dialog>
  )
}

function stateText(s: BulkState | undefined, stopped: boolean): { text: string; tone: 'muted' | 'ok' | 'warn' | 'crit' } {
  if (!s) return { text: stopped ? 'Not started' : 'Waiting', tone: 'muted' }
  switch (s.kind) {
    case 'waiting':
      return { text: 'Waiting', tone: 'muted' }
    case 'working':
      return { text: 'Starting...', tone: 'muted' }
    case 'started':
      return { text: 'Started', tone: 'ok' }
    case 'skipped':
      return { text: s.message, tone: 'warn' }
    case 'refused':
      return { text: `Not started: ${s.message}`, tone: 'warn' }
    default:
      return { text: `Failed: ${s.message}`, tone: 'crit' }
  }
}
const TONE = { muted: 'text-muted', ok: 'text-ok', warn: 'text-warn', crit: 'text-crit' }

export function UpdateAllDialog({ rows, offline, onClose }: { rows: OldHelperRow[]; offline: number; onClose: () => void }) {
  const [typed, setTyped] = useState('')
  const [states, setStates] = useState<Record<number, BulkState>>({})
  const [phase, setPhase] = useState<'ask' | 'running' | 'done'>('ask')
  const [stopReason, setStopReason] = useState<string | null>(null)
  const closed = useRef(false)

  async function start() {
    setPhase('running')
    const res = await runUpdateAll(
      rows.map((r) => r.device_id),
      (id, s) => setStates((cur) => ({ ...cur, [id]: s })),
      () => closed.current,
    )
    setStopReason(res.stopReason)
    setPhase('done')
  }
  const stopped = phase === 'done' && stopReason !== null
  const started = Object.values(states).filter((s) => s.kind === 'started').length
  const close = () => {
    closed.current = true // a run in progress stops before the next PC
    onClose()
  }
  const footer =
    phase === 'ask' ? (
      <>
        <Button onClick={close}>Cancel</Button>
        <Button variant="primary" icon={<Rocket />} disabled={!updateConfirmed(typed)} onClick={() => void start()}>
          Update {rows.length} {rows.length === 1 ? 'PC' : 'PCs'}
        </Button>
      </>
    ) : (
      <Button variant="primary" onClick={close}>
        {phase === 'running' ? 'Stop and close' : 'Close'}
      </Button>
    )
  return (
    <Dialog open onOpenChange={(v) => !v && close()} title="Update all old PC Helpers?" footer={footer}>
      <div className="flex flex-col gap-3">
        {phase === 'ask' ? (
          <>
            <p className="text-sm">
              <strong>{rows.length}</strong> online {rows.length === 1 ? 'PC' : 'PCs'} will be updated now, one after another.
            </p>
            <ul className="list-disc space-y-1 pl-5 text-sm text-muted">
              <li>People signed in on a PC get a message first. Nothing restarts a PC.</li>
              {offline > 0 ? (
                <li>
                  {offline} {offline === 1 ? 'PC is' : 'PCs are'} off or not linked. They update when they are switched on.
                </li>
              ) : null}
              <li>Trading PCs are updated now too, even in market hours (as the Update button on a PC does).</li>
              <li>A PC with updates on hold is skipped. Update it from its own row.</li>
            </ul>
            <Field label="Type update to confirm">
              {(p) => <Input {...p} value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />}
            </Field>
          </>
        ) : (
          <>
            <p className="text-sm text-muted" aria-live="polite">
              {phase === 'running' ? 'Updating...' : `Done. ${started} started.`}
            </p>
            {stopReason ? (
              <Banner kind="warn" title="The run stopped">
                {stopReason} The PCs not started are marked below.
              </Banner>
            ) : null}
            <ul className="divide-y divide-border rounded-md border border-border" data-testid="update-all-list">
              {rows.map((r) => {
                const t = stateText(states[r.device_id], stopped)
                return (
                  <li key={r.device_id} className="flex flex-wrap items-baseline justify-between gap-x-3 px-3 py-2 text-sm">
                    <span className="max-w-40 truncate font-mono text-[12.5px]" title={r.hostname}>
                      {r.hostname}
                    </span>
                    <span className={TONE[t.tone]}>{t.text}</span>
                  </li>
                )
              })}
            </ul>
          </>
        )}
      </div>
    </Dialog>
  )
}
