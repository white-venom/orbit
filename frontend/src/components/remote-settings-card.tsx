// Settings → "Remote control" (super admins): is Orbit connected to MeshCentral, how many devices are linked, what the
// person at a device sees per device type (consent), and how long a session link works.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Save } from 'lucide-react'
import { absoluteTime, relativeTime } from '@/lib/format'
import { plural } from '@/lib/locations'
import {
  CONSENT_LABELS,
  CONSENT_TYPE_LABELS,
  CONSENT_TYPES,
  FILES_ASK_LABELS,
  FILES_MODE_LABELS,
  NO_PROMPT_TYPES,
  remoteApi,
  type Consent,
  type ConsentType,
  type FilesAccess,
  type FilesAsk,
  type FilesMode,
  type MeshStatus,
  type RemoteSettings,
} from '@/lib/remote'
import type { StatusKind } from '@/lib/status'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { KeyValue, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

const CONSENTS: Consent[] = ['none', 'notify', 'prompt']
/** "File access" as it is before anyone switches it on (an older server sends no files block). */
const FILES_OFF: FilesAccess = { ask: 'nobody', mode: 'prompt', copy_notice: false }

/** A line under the fields that work differently: the console of a server, and one user's session (Remote → Screen). */
const CONSENT_TYPE_HELP: Partial<Record<ConsentType, string>> = {
  server: "No Ask first: nobody sits at a server's console. The desktop always gives at least a notice and the bar (Remote Desktop users may work on it).",
  rdp_server: "No Ask first. The desktop always gives at least a notice and the bar here (users work on it).",
  shared_pc: 'The desktop always gives at least a notice and the bar (several people work on it).',
  rdp_session:
    "One user's session chosen under Remote → Screen: that user sees it. Shadow's /noConsentPrompt only with No notice (Windows shadowing tells nothing without its prompt).",
}

function connection(s: MeshStatus): { kind: StatusKind; label: string } {
  if (s.demo) return { kind: 'info', label: 'Demo' }
  if (!s.configured) return { kind: 'warn', label: 'Not set up' }
  if (!s.reachable) return { kind: 'crit', label: 'Not reachable' }
  return { kind: 'ok', label: 'Connected' }
}

function ConnectionSection() {
  const q = useQuery({ queryKey: ['mesh-status'], queryFn: remoteApi.meshStatus, staleTime: 30_000, retry: false })
  return (
    <section aria-labelledby="remote-connection" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="remote-connection" className="text-base font-medium">
          MeshCentral connection
        </h3>
        <Button size="sm" variant="ghost" icon={<RefreshCw className={q.isFetching ? 'animate-spin' : undefined} />} onClick={() => void q.refetch()} disabled={q.isFetching}>
          Check again
        </Button>
      </div>
      {q.isLoading ? (
        <Skeleton className="h-16 w-full" />
      ) : q.isError || !q.data ? (
        <p role="alert" className="text-sm text-crit">
          Could not check: {q.error instanceof Error ? q.error.message : 'unknown error'}
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={connection(q.data)} />
            <span className="min-w-0 text-sm text-muted [overflow-wrap:anywhere]">{q.data.message}</span>
          </div>
          <KeyValue
            items={[
              ['MeshCentral account', q.data.user ?? '—', !!q.data.user],
              ['Device group', q.data.groups ?? '—'],
              ['Devices in the group', q.data.reachable ? `${q.data.nodes} (${q.data.online} online)` : '—'],
              [
                'Linked devices',
                `${plural(q.data.devices_linked, 'approved device')} whose Orbit agent reported ${q.data.devices_linked === 1 ? 'its' : 'their'} MeshCentral id`,
              ],
              [
                'Last sync',
                q.data.last_sync_at ? (
                  <span title={absoluteTime(q.data.last_sync_at)}>{relativeTime(q.data.last_sync_at)}</span>
                ) : (
                  (q.data.last_sync_error ?? 'Not yet')
                ),
              ],
            ]}
          />
        </>
      )}
    </section>
  )
}

function SettingsForm({ current }: { current: RemoteSettings }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [consent, setConsent] = useState<Record<ConsentType, Consent>>(current.consent)
  const [minutes, setMinutes] = useState(String(current.session_minutes))
  const savedFiles = current.files ?? FILES_OFF
  const [files, setFiles] = useState<FilesAccess>(savedFiles)
  const filesDiff: Partial<FilesAccess> = {}
  for (const k of ['ask', 'mode', 'copy_notice'] as const) {
    if (files[k] !== savedFiles[k]) Object.assign(filesDiff, { [k]: files[k] })
  }
  const n = Number(minutes)
  const minutesError =
    !Number.isInteger(n) || n < current.min_minutes || n > current.max_minutes
      ? `A whole number from ${current.min_minutes} to ${current.max_minutes}`
      : null
  const changed =
    CONSENT_TYPES.some((t) => consent[t] !== current.consent[t]) ||
    (!minutesError && n !== current.session_minutes) ||
    Object.keys(filesDiff).length > 0
  const save = useMutation({
    mutationFn: () => {
      const diff: Partial<Record<ConsentType, Consent>> = {}
      for (const t of CONSENT_TYPES) if (consent[t] !== current.consent[t]) diff[t] = consent[t]
      return remoteApi.updateSettings({
        ...(Object.keys(diff).length ? { consent: diff } : {}),
        ...(n !== current.session_minutes ? { session_minutes: n } : {}),
        ...(Object.keys(filesDiff).length ? { files: filesDiff } : {}),
      })
    },
    onSuccess: (saved) => {
      qc.setQueryData(['remote-settings'], saved)
      toast.success('Remote control settings saved')
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not save'),
  })

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault()
        if (!minutesError && changed) save.mutate()
      }}
    >
      <section aria-labelledby="remote-consent" className="flex flex-col gap-2">
        <h3 id="remote-consent" className="text-base font-medium">
          What the person at the device sees
        </h3>
        <ul className="flex flex-col gap-1 text-xs text-muted">
          {CONSENTS.map((c) => (
            <li key={c}>
              <span className="font-medium text-text">{CONSENT_LABELS[c].label}:</span> {CONSENT_LABELS[c].help}
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted">
          Servers and RDP servers no longer offer Ask first: one saved before now works as Notice and bar (noted once in the audit log).
        </p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {CONSENT_TYPES.map((t) => (
            <Field key={t} label={CONSENT_TYPE_LABELS[t]} help={CONSENT_TYPE_HELP[t]}>
              {(p) => (
                <NativeSelect {...p} value={consent[t]} onChange={(e) => setConsent({ ...consent, [t]: e.target.value as Consent })}>
                  {CONSENTS.filter((c) => c !== 'prompt' || !NO_PROMPT_TYPES.includes(t)).map((c) => (
                    <option key={c} value={c}>
                      {CONSENT_LABELS[c].label}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
          ))}
        </div>
      </section>
      {/* Request 99: file access with permission. Raises the device types' mode above for Files, never lowers it. */}
      {current.files ? (
        <section aria-labelledby="remote-files" className="flex flex-col gap-2">
          <h3 id="remote-files" className="text-base font-medium">
            File access
          </h3>
          <p className="text-xs text-muted">
            Before Remote → Files opens a PC (Orbit&apos;s file explorer, or a link with Files), the person at the PC is asked
            with the name of who wants in. Nobody answering means no: it is denied after {current.consent_timeout_seconds ?? 60} seconds.
            Servers and RDP servers only get the notice and the bar (nobody sits at them). Every request, answer and copy is
            in the audit log.
          </p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Who must ask first">
              {(p) => (
                <NativeSelect {...p} value={files.ask} onChange={(e) => setFiles({ ...files, ask: e.target.value as FilesAsk })}>
                  {(Object.keys(FILES_ASK_LABELS) as FilesAsk[]).map((a) => (
                    <option key={a} value={a}>
                      {FILES_ASK_LABELS[a]}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
            <Field
              label="How"
              help={files.ask === 'nobody' ? 'Applies once someone must ask.' : undefined}
            >
              {(p) => (
                <NativeSelect
                  {...p}
                  value={files.mode}
                  disabled={files.ask === 'nobody'}
                  onChange={(e) => setFiles({ ...files, mode: e.target.value as FilesMode })}
                >
                  {(Object.keys(FILES_MODE_LABELS) as FilesMode[]).map((m) => (
                    <option key={m} value={m}>
                      {FILES_MODE_LABELS[m]}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
          </div>
          <Checkbox
            checked={files.copy_notice}
            onCheckedChange={(v) => setFiles({ ...files, copy_notice: v })}
            label="Tell the PC when IT copies a file off it"
            description={
              'A message on the PC ("Orbit message from <your name>: copied report.pdf from this PC"), at most one every 2 minutes per file session. PCs and RDP-connected PCs with Windows only: on a server or shared PC it would reach every signed-in user.'
            }
          />
        </section>
      ) : null}
      <Field
        label="Session link works for (minutes)"
        className="max-w-xs"
        error={minutesError}
        help="The session ends when its link does. Whoever started it can end it sooner with End now."
      >
        {(p) => (
          <Input
            {...p}
            type="number"
            inputMode="numeric"
            min={current.min_minutes}
            max={current.max_minutes}
            value={minutes}
            onChange={(e) => setMinutes(e.target.value)}
          />
        )}
      </Field>
      <div>
        <Button type="submit" variant="primary" icon={<Save />} loading={save.isPending} disabled={!changed || !!minutesError}>
          Save
        </Button>
      </div>
    </form>
  )
}

export function RemoteControlCard() {
  const settings = useQuery({ queryKey: ['remote-settings'], queryFn: remoteApi.settings })
  return (
    <Card>
      <CardHeader
        title="Remote control"
        description="Remote sessions through MeshCentral. Only super admins can change these settings; they apply to everyone who starts a session."
      />
      <CardBody className="flex flex-col gap-5">
        <ConnectionSection />
        <div className="h-px bg-border" aria-hidden />
        {settings.isLoading ? (
          <Skeleton className="h-40 w-full" />
        ) : settings.isError || !settings.data ? (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-crit">
              Could not load the settings: {settings.error instanceof Error ? settings.error.message : 'unknown error'}
            </p>
            <Button size="sm" icon={<RefreshCw />} onClick={() => void settings.refetch()}>
              Retry
            </Button>
          </div>
        ) : (
          // Keyed on the saved values, so the form starts again from them after a save.
          <SettingsForm key={JSON.stringify(settings.data)} current={settings.data} />
        )}
      </CardBody>
    </Card>
  )
}
