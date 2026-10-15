// Admin → Install codes (Phase 2b): the install code switch (does Orbit Setup ask for a code), make a code for Orbit
// Setup (with a QR code of the download page; "Show code" brings a working one back after "Confirm it's you"), the
// codes' uses, expiry and the PCs that joined with each, cancel one, and where staff get Orbit Setup (the Orbit page,
// the public page, a pendrive).
import { useMemo, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Ban, Check, Copy, Download, ExternalLink, Eye, Globe, KeyRound, Monitor, Pencil, Plus, QrCode as QrIcon, Usb } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { PcUserLine } from '@/components/pc-name'
import { useTree } from '@/lib/queries'
import { absoluteTime } from '@/lib/format'
import { copyText } from '@/lib/install-agent'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  codeStateStatus,
  codeWhere,
  describeError,
  joinedStateStatus,
  OLD_CODE_NOTE,
  orbitGetUrl,
  REQUIRE_CODE_LABEL,
  REQUIRE_CODE_OFF_NOTE,
  requireCodeSummary,
  revealState,
  SETUP_EXE_URL,
  setupApi,
  timeLeft,
  usesText,
  VALID_FOR,
  withCode,
  type CodePc,
  type InstallCode,
  type InstallCodeCreated,
} from '@/lib/setup'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { QrCode } from '@/components/qr-code'
import { ExportButton } from '@/components/export/export-button'

/** A read-only address with Copy (and Open) buttons. */
function CopyLine({ value, what, open = false, id }: { value: string; what: string; open?: boolean; id: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const box = useRef<HTMLDivElement>(null)
  const copy = async () => {
    const ok = await copyText(value, box.current)
    setState(ok ? 'copied' : 'failed')
    if (ok) setTimeout(() => setState('idle'), 2000)
  }
  return (
    <div ref={box} className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id={id}
          readOnly
          value={value}
          aria-label={what}
          className="min-w-0 flex-1 basis-56 font-mono text-[12.5px]"
          onFocus={(e) => e.currentTarget.select()}
        />
        <Button size="sm" icon={state === 'copied' ? <Check /> : <Copy />} aria-label={`Copy ${what}`} onClick={() => void copy()}>
          {state === 'copied' ? 'Copied' : 'Copy'}
        </Button>
        {open ? (
          <a
            href={value}
            target="_blank"
            rel="noreferrer"
            className="inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-sm font-medium text-link hover:bg-surface-2"
          >
            <ExternalLink className="size-4" aria-hidden />
            Open
          </a>
        ) : null}
      </div>
      {state === 'failed' ? (
        <p role="alert" className="text-xs text-crit">
          Could not copy. Select the text and copy it by hand.
        </p>
      ) : null}
    </div>
  )
}

// ---- the install code switch ----------------------------------------------------------------------------------------

/** A switch (on / off) with a visible label elsewhere (aria-labelledby). */
function Switch({
  checked,
  onChange,
  disabled,
  labelledBy,
  describedBy,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  disabled?: boolean
  labelledBy: string
  describedBy?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        'relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors duration-[120ms] disabled:opacity-50',
        checked ? 'border-primary bg-primary' : 'border-border-strong bg-surface-3',
      )}
    >
      <span
        aria-hidden
        className={cn(
          'inline-block size-3.5 rounded-full bg-surface shadow-sm transition-transform duration-[120ms]',
          checked ? 'translate-x-[18px]' : 'translate-x-0.5',
        )}
      />
    </button>
  )
}

/** "Ask for an install code in Orbit Setup": super admins change it after "Confirm it's you". */
function RequireCodeCard({ canEdit }: { canEdit: boolean }) {
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: ['install-code-settings'], queryFn: setupApi.settings })
  const save = useMutation({
    mutationFn: (on: boolean) => setupApi.setRequireCode(on),
    onSuccess: (s) => {
      qc.setQueryData(['install-code-settings'], s)
      toast.success(s.require_code ? 'Orbit Setup asks for an install code again' : 'Orbit Setup no longer asks for an install code')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(describeError(e, 'Could not change the setting'))
    },
  })
  const on = q.data?.require_code ?? true
  return (
    <Card>
      <CardBody className="flex flex-col gap-3">
        <div className="flex items-start gap-3">
          <Switch
            checked={on}
            onChange={(v) => save.mutate(v)}
            disabled={!canEdit || !q.data || save.isPending}
            labelledBy="require-code-label"
            describedBy="require-code-note"
          />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span id="require-code-label" className="text-base font-medium text-text">
              {REQUIRE_CODE_LABEL}
            </span>
            <span id="require-code-note" className="text-xs text-subtle">
              {REQUIRE_CODE_OFF_NOTE}
              {canEdit ? '' : ' Only super admins can change this.'}
            </span>
          </div>
        </div>
        {q.isError ? (
          <p role="alert" className="text-xs text-crit">
            {describeError(q.error, 'Could not load the setting')}
          </p>
        ) : null}
        {q.data && !on ? (
          <Banner kind="warn" title="Orbit Setup doesn't ask for an install code">
            {requireCodeSummary(false)} Codes still work: they preselect the branch and room.
          </Banner>
        ) : null}
      </CardBody>
    </Card>
  )
}

// ---- the PCs that joined with a code --------------------------------------------------------------------------------

function CodePcsDialog({ code, onClose }: { code: InstallCode; onClose: () => void }) {
  const q = useQuery({ queryKey: ['install-code-pcs', code.id], queryFn: () => setupApi.codePcs(code.id) })
  const cols: Column<CodePc>[] = [
    {
      key: 'pc',
      header: 'PC',
      sort: (p) => (p.alias ?? p.hostname).toLowerCase(),
      className: 'whitespace-normal',
      cell: (p) => (
        <span className="flex min-w-36 flex-col leading-tight">
          {p.device_id != null ? (
            <Link to={`/devices/${p.device_id}`} className="font-medium text-link hover:underline">
              {p.alias ?? p.hostname}
            </Link>
          ) : (
            <span className="font-medium">{p.alias ?? p.hostname}</span>
          )}
          {p.alias ? <span className="font-mono text-xs text-subtle">{p.hostname}</span> : null}
          <PcUserLine user={p.user_name} />
        </span>
      ),
    },
    { key: 'room', header: 'Room asked for', sort: (p) => p.room ?? '', cell: (p) => p.room ?? '—' },
    {
      key: 'joined',
      header: 'Joined',
      sort: (p) => Date.parse(p.enrolled_at),
      cell: (p) => <span className="text-muted">{absoluteTime(p.enrolled_at)}</span>,
    },
    { key: 'state', header: 'State', sort: (p) => p.state, cell: (p) => <StatusBadge status={joinedStateStatus[p.state]} /> },
  ]
  return (
    <Dialog
      open
      onOpenChange={(v) => (v ? null : onClose())}
      size="detail"
      title={`PCs that joined with “${code.label}”`}
      description={`${codeWhere(code)} · ${usesText(code)} used. Installing: Orbit Setup ran, the PC's agent hasn't reported yet.`}
      footer={
        <Button variant="primary" onClick={onClose}>
          Close
        </Button>
      }
    >
      {q.isError && !q.data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <DataTable
          caption={`PCs that joined with ${code.label}`}
          rows={q.data?.items}
          loading={q.isLoading}
          columns={cols}
          rowKey={(p) => p.enrollment_id}
          initialSort={{ key: 'joined', dir: 'desc' }}
          empty={
            <EmptyState icon={<Monitor />} title="No PC has joined with this code yet">
              PCs show here once Orbit Setup has sent their details with it.
            </EmptyState>
          }
        />
      )}
    </Dialog>
  )
}

// ---- where staff get Orbit Setup ------------------------------------------------------------------------------------

function PublicUrlEditor({ current, onDone }: { current: string | null; onDone: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [value, setValue] = useState(current ?? '')
  const save = useMutation({
    mutationFn: () => setupApi.setPublicUrl(value.trim() || null),
    onSuccess: (r) => {
      toast.success(r.public_url ? 'Public download page saved' : 'Public download page removed')
      void qc.invalidateQueries({ queryKey: ['install-codes'] })
      onDone()
    },
  })
  const submit = (e: FormEvent) => {
    e.preventDefault()
    save.mutate()
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-2">
      <Field
        label="Public page address"
        help="The https:// address of the public Vercel page, e.g. https://orbit-setup.vercel.app. Leave empty to remove it."
        error={save.isError ? describeError(save.error, 'Could not save') : null}
      >
        {(p) => (
          <Input {...p} value={value} onChange={(e) => setValue(e.target.value)} placeholder="https://orbit-setup.vercel.app" inputMode="url" />
        )}
      </Field>
      <div className="flex gap-2">
        <Button type="submit" size="sm" variant="primary" loading={save.isPending}>
          Save
        </Button>
        <Button size="sm" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

function ShareCard({ publicUrl, canEdit }: { publicUrl: string | null; canEdit: boolean }) {
  const [editing, setEditing] = useState(false)
  const lan = orbitGetUrl(window.location)
  return (
    <Card>
      <CardHeader title="Where staff get Orbit Setup" description="Send one of these with an install code. The code goes after #code= in the link." />
      <CardBody className="grid gap-5 lg:grid-cols-3">
        <section aria-labelledby="share-lan" className="flex flex-col gap-2">
          <h3 id="share-lan" className="flex items-center gap-1.5 text-sm font-semibold">
            <KeyRound className="size-4 text-muted" aria-hidden />
            Orbit's own page
          </h3>
          <CopyLine id="share-lan-url" value={lan} what="the Orbit download page address" open />
          <p className="text-xs text-subtle">Works on the office network, without signing in.</p>
        </section>
        <section aria-labelledby="share-public" className="flex flex-col gap-2">
          <h3 id="share-public" className="flex items-center gap-1.5 text-sm font-semibold">
            <Globe className="size-4 text-muted" aria-hidden />
            Public page
          </h3>
          {editing ? (
            <PublicUrlEditor current={publicUrl} onDone={() => setEditing(false)} />
          ) : (
            <>
              {publicUrl ? (
                <CopyLine id="share-public-url" value={publicUrl} what="the public download page address" open />
              ) : (
                <p className="text-sm text-muted">Not set yet.</p>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <p className="flex-1 text-xs text-subtle">A short address that opens anywhere; Orbit Setup still needs the office network.</p>
                {canEdit ? (
                  <Button size="sm" variant="ghost" icon={<Pencil />} onClick={() => setEditing(true)}>
                    {publicUrl ? 'Change' : 'Set address'}
                  </Button>
                ) : null}
              </div>
            </>
          )}
        </section>
        <section aria-labelledby="share-usb" className="flex flex-col gap-2">
          <h3 id="share-usb" className="flex items-center gap-1.5 text-sm font-semibold">
            <Usb className="size-4 text-muted" aria-hidden />
            Pendrive
          </h3>
          <a
            href={SETUP_EXE_URL}
            className="inline-flex h-8 w-fit items-center gap-2 rounded-md border border-border-strong bg-surface px-3 text-base font-medium text-text hover:bg-surface-2"
          >
            <Download className="size-4" aria-hidden />
            Download Orbit Setup
          </a>
          <p className="text-xs text-subtle">Copy Orbit Setup.exe to a pendrive and run it on each PC. Windows usually doesn't warn about it there.</p>
        </section>
      </CardBody>
    </Card>
  )
}

// ---- make a code ----------------------------------------------------------------------------------------------------

function CreateCodeDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (c: InstallCodeCreated) => void }) {
  const tree = useTree()
  const qc = useQueryClient()
  const [label, setLabel] = useState('')
  const [hours, setHours] = useState('24')
  const [uses, setUses] = useState('10')
  const [branch, setBranch] = useState('')
  const [room, setRoom] = useState('')
  const [touched, setTouched] = useState(false)
  const rooms = useMemo(() => tree.data?.find((b) => String(b.id) === branch)?.rooms ?? [], [tree.data, branch])
  const usesNum = Number(uses)
  const usesOk = Number.isInteger(usesNum) && usesNum >= 1 && usesNum <= 500
  const labelOk = label.trim().length > 0

  const make = useMutation({
    mutationFn: () =>
      setupApi.createCode({
        label: label.trim(),
        valid_hours: Number(hours),
        max_uses: usesNum,
        branch_id: branch ? Number(branch) : null,
        room_id: room ? Number(room) : null,
      }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: ['install-codes'] })
      onCreated(c)
    },
  })
  const submit = (e: FormEvent) => {
    e.preventDefault()
    setTouched(true)
    if (labelOk && usesOk) make.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => (v ? null : onClose())}
      title="Make an install code"
      description="Orbit Setup asks for it on each PC. You see the code only once, right after this."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="make-code" variant="primary" icon={<KeyRound />} loading={make.isPending}>
            Make code
          </Button>
        </>
      }
    >
      <form id="make-code" onSubmit={submit} className="flex flex-col gap-4" noValidate>
        <Field label="Name" help="What it is for, e.g. “Accounts room PCs”." error={touched && !labelOk ? 'Give the code a name' : null}>
          {(p) => <Input {...p} autoFocus maxLength={120} value={label} onChange={(e) => setLabel(e.target.value)} />}
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Works for">
            {(p) => (
              <NativeSelect {...p} value={hours} onChange={(e) => setHours(e.target.value)}>
                {VALID_FOR.map((o) => (
                  <option key={o.hours} value={o.hours}>
                    {o.label}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Number of PCs" help="1 to 500." error={touched && !usesOk ? 'A number from 1 to 500' : null}>
            {(p) => <Input {...p} type="number" min={1} max={500} inputMode="numeric" value={uses} onChange={(e) => setUses(e.target.value)} />}
          </Field>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Branch" help="Optional. PCs can then pick only its rooms.">
            {(p) => (
              <NativeSelect
                {...p}
                value={branch}
                onChange={(e) => {
                  setBranch(e.target.value)
                  setRoom('')
                }}
              >
                <option value="">Any branch I manage</option>
                {(tree.data ?? []).map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Room" help={branch ? 'Optional. Every PC then asks for this room.' : 'Choose a branch first.'}>
            {(p) => (
              <NativeSelect {...p} value={room} onChange={(e) => setRoom(e.target.value)} disabled={!branch}>
                <option value="">Any room in the branch</option>
                {rooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        </div>
        {make.isError ? (
          <p role="alert" className="text-sm text-crit">
            {describeError(make.error, 'Could not make the code')}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}

/** The new code (or one shown again): big, with Copy, the links and a QR code of the download page. */
function NewCodeDialog({
  code,
  publicUrl,
  again = false,
  onClose,
}: {
  code: InstallCodeCreated
  publicUrl: string | null
  again?: boolean
  onClose: () => void
}) {
  const [which, setWhich] = useState<'lan' | 'public'>('lan')
  const [copied, setCopied] = useState<'idle' | 'copied' | 'failed'>('idle')
  const box = useRef<HTMLDivElement>(null)
  const lanLink = orbitGetUrl(window.location, code.code)
  const publicLink = publicUrl ? withCode(publicUrl, code.code) : null
  const qrLink = which === 'public' && publicLink ? publicLink : lanLink
  const copyCode = async () => {
    const ok = await copyText(code.code, box.current)
    setCopied(ok ? 'copied' : 'failed')
    if (ok) setTimeout(() => setCopied('idle'), 2000)
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => (v ? null : onClose())}
      size="detail"
      title={`Install code: ${code.label}`}
      description={`${codeWhere(code)} · ${usesText(code)} · until ${absoluteTime(code.expires_at)}`}
      footer={
        <Button variant="primary" onClick={onClose}>
          Done
        </Button>
      }
    >
      <div ref={box} className="flex flex-col gap-5">
        <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2 p-4">
          <p className="text-xs font-medium uppercase tracking-[0.04em] text-muted">The code</p>
          <div className="flex flex-wrap items-center gap-3">
            <p data-testid="new-install-code" className="font-mono text-2xl font-semibold tracking-[0.12em]">
              {code.code}
            </p>
            <Button size="sm" icon={copied === 'copied' ? <Check /> : <Copy />} onClick={() => void copyCode()} aria-label="Copy the code">
              {copied === 'copied' ? 'Copied' : 'Copy'}
            </Button>
          </div>
          <p aria-live="polite" className="text-xs text-subtle">
            {copied === 'failed' ? 'Could not copy: select the code and copy it by hand. ' : ''}
            {again
              ? 'Shown again after you confirmed it’s you; this is in the audit log.'
              : 'Orbit keeps it encrypted: while it works, “Show code” brings it back after you confirm it’s you.'}
          </p>
        </div>

        <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
          <div className="flex flex-col items-center gap-2">
            <QrCode value={qrLink} label={`QR code of ${qrLink}`} />
            {publicLink ? (
              <div role="group" aria-label="QR code for" className="inline-flex rounded-md border border-border-strong p-0.5">
                {(['lan', 'public'] as const).map((k) => (
                  <button
                    key={k}
                    type="button"
                    aria-pressed={which === k}
                    onClick={() => setWhich(k)}
                    className={cn(
                      'rounded-sm px-2 py-0.5 text-xs font-medium',
                      which === k ? 'bg-surface-3 text-text' : 'text-muted hover:text-text',
                    )}
                  >
                    {k === 'lan' ? 'Orbit page' : 'Public page'}
                  </button>
                ))}
              </div>
            ) : (
              <span className="flex items-center gap-1 text-xs text-subtle">
                <QrIcon className="size-3.5" aria-hidden />
                Orbit's download page
              </span>
            )}
          </div>
          <div className="flex min-w-0 flex-1 flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="new-code-lan" className="text-sm font-medium">
                Link for PCs on the office network
              </label>
              <CopyLine id="new-code-lan" value={lanLink} what="the link with the code" />
            </div>
            {publicLink ? (
              <div className="flex flex-col gap-1.5">
                <label htmlFor="new-code-public" className="text-sm font-medium">
                  Public link
                </label>
                <CopyLine id="new-code-public" value={publicLink} what="the public link with the code" />
              </div>
            ) : null}
            <p className="text-xs text-subtle">
              The link opens the download page with the code filled in. Anyone who has the code can install Orbit on a
              PC on the office network until it ends; each PC still waits for your approval under Pending.
            </p>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

// ---- the page -------------------------------------------------------------------------------------------------------

export function InstallCodesPage() {
  const codes = useQuery({ queryKey: ['install-codes'], queryFn: setupApi.codes })
  const qc = useQueryClient()
  const toast = useToast()
  const { isSuperAdmin } = useAuth()
  const [creating, setCreating] = useState(false)
  const [created, setCreated] = useState<{ code: InstallCodeCreated; again: boolean } | null>(null)
  const [revoking, setRevoking] = useState<InstallCode | null>(null)
  const [pcsOf, setPcsOf] = useState<InstallCode | null>(null)

  // "Show code": the server asks "Confirm it's you" first (the dialog comes up by itself, lib/api.ts).
  const reveal = useMutation({
    mutationFn: (id: number) => setupApi.revealCode(id),
    onSuccess: (c) => setCreated({ code: c, again: true }),
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(describeError(e, 'Could not show the code'))
    },
  })

  const revoke = useMutation({
    mutationFn: (id: number) => setupApi.revokeCode(id),
    onSuccess: (c) => {
      toast.success(`Install code “${c.label}” cancelled`)
      setRevoking(null)
      void qc.invalidateQueries({ queryKey: ['install-codes'] })
    },
    onError: (e) => toast.error(describeError(e, 'Could not cancel the code')),
  })

  const cols: Column<InstallCode>[] = [
    {
      key: 'label',
      header: 'Code',
      sort: (c) => c.label.toLowerCase(),
      className: 'whitespace-normal',
      cell: (c) => (
        <span className="flex min-w-40 flex-col leading-tight">
          <span className="font-medium">{c.label}</span>
          <span className="text-xs text-subtle">
            <span className="font-mono">…{c.hint}</span> · {codeWhere(c)}
          </span>
          {revealState(c) === 'old' ? <span className="text-xs text-subtle">{OLD_CODE_NOTE}</span> : null}
        </span>
      ),
    },
    { key: 'state', header: 'State', sort: (c) => c.state, cell: (c) => <StatusBadge status={codeStateStatus[c.state]} /> },
    { key: 'uses', header: 'Used', align: 'right', sort: (c) => c.uses, cell: (c) => usesText(c) },
    {
      key: 'pcs',
      header: 'PCs',
      align: 'right',
      sort: (c) => c.pcs ?? 0,
      cell: (c) => (
        <Button
          size="sm"
          variant="ghost"
          icon={<Monitor />}
          onClick={() => setPcsOf(c)}
          aria-label={`PCs that joined with ${c.label}: ${c.pcs ?? 0}`}
        >
          {c.pcs ?? 0}
        </Button>
      ),
    },
    {
      key: 'expires',
      header: 'Ends',
      sort: (c) => Date.parse(c.expires_at),
      cell: (c) => (
        <Tooltip content={absoluteTime(c.expires_at)}>
          <span className="text-muted">{c.state === 'active' || c.state === 'used_up' ? timeLeft(c.expires_at) : absoluteTime(c.expires_at)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'made',
      header: 'Made by',
      sort: (c) => Date.parse(c.created_at),
      hideBelow: 'md',
      cell: (c) => (
        <span className="flex flex-col leading-tight">
          <span>{c.created_by}</span>
          <span className="text-xs text-subtle">{absoluteTime(c.created_at)}</span>
        </span>
      ),
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (c) => (
        <span className="inline-flex flex-wrap justify-end gap-2">
          {revealState(c) === 'show' ? (
            <Button
              size="sm"
              icon={<Eye />}
              loading={reveal.isPending && reveal.variables === c.id}
              onClick={() => reveal.mutate(c.id)}
              aria-label={`Show the code ${c.label}`}
            >
              Show code
            </Button>
          ) : null}
          {c.state === 'active' || c.state === 'used_up' ? (
            <Button size="sm" variant="danger" icon={<Ban />} onClick={() => setRevoking(c)} aria-label={`Cancel the code ${c.label}`}>
              Cancel
            </Button>
          ) : null}
        </span>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Install codes"
        description="A code lets Orbit Setup install on PCs for a limited time and number of PCs. Each PC then waits under Pending for your approval."
        actions={
          <>
            <ExportButton page="install-codes" />
            <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>
              Make a code
            </Button>
          </>
        }
      />
      <div className="flex flex-col gap-4">
        <RequireCodeCard canEdit={isSuperAdmin} />
        {codes.data ? <ShareCard publicUrl={codes.data.public_url} canEdit={codes.data.can_edit_public_url || isSuperAdmin} /> : null}
        <Card>
          <CardHeader title="Codes" description={codes.data ? `${codes.data.total} ${codes.data.total === 1 ? 'code' : 'codes'}` : undefined} />
          {codes.isError && !codes.data ? (
            <ErrorState error={codes.error} onRetry={() => void codes.refetch()} />
          ) : (
            <DataTable
              caption="Install codes"
              rows={codes.data?.items}
              loading={codes.isLoading}
              columns={cols}
              rowKey={(c) => c.id}
              empty={
                <EmptyState
                  icon={<KeyRound />}
                  title="No install codes yet"
                  action={
                    <Button size="sm" variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>
                      Make a code
                    </Button>
                  }
                >
                  Make a code, then send the download page with it to the person setting up the PCs.
                </EmptyState>
              }
            />
          )}
        </Card>
      </div>
      {creating ? (
        <CreateCodeDialog
          onClose={() => setCreating(false)}
          onCreated={(c) => {
            setCreating(false)
            setCreated({ code: c, again: false })
          }}
        />
      ) : null}
      {created ? (
        <NewCodeDialog
          code={created.code}
          again={created.again}
          publicUrl={codes.data?.public_url ?? null}
          onClose={() => setCreated(null)}
        />
      ) : null}
      {pcsOf ? <CodePcsDialog code={pcsOf} onClose={() => setPcsOf(null)} /> : null}
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(v) => (v ? null : setRevoking(null))}
        title={revoking ? `Cancel the install code “${revoking.label}”?` : 'Cancel the install code?'}
        body="Orbit Setup can't use it any more. PCs already installed with it stay as they are."
        confirmLabel="Cancel the code"
        loading={revoke.isPending}
        onConfirm={() => revoking && revoke.mutate(revoking.id)}
      />
    </div>
  )
}
