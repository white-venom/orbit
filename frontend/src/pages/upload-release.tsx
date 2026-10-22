// Admin → Agent updates → "Upload release" (super admins; requests 138, 142, 145). One short dialog:
//   1. What to publish: build and sign the newest PC Helper on the Orbit PC (the Orbit Signer), or upload a release
//      file that was built and signed elsewhere. The first time, the Orbit PC is paired here.
//   2. The signing password (build only). Orbit then asks "Confirm it's you" by itself when that is due.
//   3. Progress, then Done with "Upload only" or "Roll out to all PCs".
// Every error shows in plain words on the step where it happened (lib/upload-release.ts).
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, ChevronRight, Hammer, Loader2, RotateCcw, Rocket, Unlink, Upload, X } from 'lucide-react'
import { formatSize } from '@/lib/agent-updates'
import {
  MAX_RELEASE_BYTES,
  RELEASE_HELP,
  RELEASES_QUERY_KEY,
  rollOut,
  rollOutLines,
  rollOutPreview,
  shortHash,
  uploadRelease,
  validateReleaseFile,
  versionFromFileName,
  type ReleaseUploadResult,
} from '@/lib/agent-releases'
import { cancelSignJob, createSignJob, encryptPassphrase, SIGNING_QUERY_KEY, signingStatus, unpairSigner, type SigningStatus, type SignJob, type SignerInfo } from '@/lib/signing'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  buildBlocker,
  explainError,
  explainJobFailure,
  signerReady,
  stageAfterChoice,
  stageWhilePairing,
  stepCounter,
  type Failure,
  type UploadMode,
  type UploadStage,
} from '@/lib/upload-release'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Banner } from '@/components/ui/feedback'
import { Checkbox, Field } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { useToast } from '@/components/ui/toast'
import { PairPanel, SignerFacts, StepList } from './agent-signing'

const MAX_PASSWORD = 200

function refreshLists(qc: ReturnType<typeof useQueryClient>) {
  void qc.invalidateQueries({ queryKey: RELEASES_QUERY_KEY })
  void qc.invalidateQueries({ queryKey: ['agent-updates'] })
  void qc.invalidateQueries({ queryKey: ['agent-installer'] })
}

function ErrorLine({ failure }: { failure: Failure }) {
  return (
    <p role="alert" className="flex items-start gap-1.5 text-sm text-crit">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      {failure.message}
    </p>
  )
}

function Choice({ checked, onChange, title, children }: { checked: boolean; onChange: () => void; title: string; children: ReactNode }) {
  return (
    <label
      className={`flex cursor-pointer items-start gap-3 rounded-md border p-3 ${checked ? 'border-primary bg-primary/5' : 'border-border hover:bg-surface-2'}`}
    >
      <input type="radio" name="upload-release-mode" checked={checked} onChange={onChange} className="mt-1 size-4 accent-primary" />
      <span className="flex min-w-0 flex-col gap-0.5">
        <span className="text-sm font-medium text-text">{title}</span>
        <span className="text-xs text-muted">{children}</span>
      </span>
    </label>
  )
}

export function UploadReleaseDialog({ onClose, maxBytes = MAX_RELEASE_BYTES }: { onClose: () => void; maxBytes?: number }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [modeState, setMode] = useState<UploadMode>('build')
  const [stageState, setStage] = useState<UploadStage>('what')
  const [resumeOk, setResumeOk] = useState(true)
  const [failure, setFailure] = useState<Failure | null>(null)
  // build
  const [password, setPassword] = useState('')
  const [useForNew, setUseForNew] = useState(true)
  const [publishSetup, setPublishSetup] = useState(true)
  const [notes, setNotes] = useState<string | null>(null)
  const [more, setMore] = useState(false)
  const [jobId, setJobId] = useState<number | null>(null)
  const [confirmUnpair, setConfirmUnpair] = useState(false)
  // file
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [fileResult, setFileResult] = useState<ReleaseUploadResult | null>(null)
  const [progress, setProgress] = useState<{ loaded: number; total: number } | null>(null)
  const [rolling, setRolling] = useState<string | null>(null)
  const abort = useRef<AbortController | null>(null)

  const q = useQuery({
    queryKey: SIGNING_QUERY_KEY,
    queryFn: signingStatus,
    retry: false,
    refetchInterval: (query) => {
      const j = query.state.data?.job
      return j && (j.state === 'waiting' || j.state === 'running') ? 2_000 : stageState === 'pair' ? 3_000 : 10_000
    },
  })
  const s: SigningStatus | undefined = q.data
  const signer: SignerInfo | null = s?.signer ?? null
  // A job that was already running when the dialog opened: its progress shows again until the person moves on.
  const activeJob = s?.job && (s.job.state === 'waiting' || s.job.state === 'running') ? s.job : null
  const resumeJob = resumeOk && jobId === null && stageState === 'what' ? activeJob : null
  const mode: UploadMode = resumeJob ? 'build' : modeState
  const stage: UploadStage = resumeJob ? 'working' : stageState
  if (resumeJob) {
    // Keep following that job after it ends (the Done step), not only while it runs.
    setJobId(resumeJob.id)
    setMode('build')
    setStage('working')
  }
  const effStage = stageWhilePairing(stage, s)
  const job: SignJob | null = jobId !== null ? (s?.job?.id === jobId ? s.job : null) : resumeJob

  // When the job ends well, the release lists change.
  const refreshed = useRef<number | null>(null)
  useEffect(() => {
    if (job?.state === 'done' && refreshed.current !== job.id) {
      refreshed.current = job.id
      refreshLists(qc)
    }
  }, [job, qc])

  // What the dialog shows: a finished job decides for itself.
  let view: UploadStage = effStage
  let shown: Failure | null = failure
  if (mode === 'build' && effStage === 'working' && job) {
    if (job.state === 'done') view = 'done'
    else if (job.state === 'failed' || job.state === 'expired' || job.state === 'cancelled') {
      shown = explainJobFailure(job)
      view = shown.back === 'password' ? 'password' : 'working'
    }
  }
  if (mode === 'file' && fileResult) view = 'done'
  const jobActive = !!job && (job.state === 'waiting' || job.state === 'running')

  const upload = useMutation({
    mutationFn: () => {
      abort.current = new AbortController()
      return uploadRelease(file as File, (loaded, total) => setProgress({ loaded, total }), abort.current.signal)
    },
    onSuccess: (r) => {
      setProgress(null)
      setFileResult(r)
      refreshLists(qc)
      toast.success(r.message)
    },
    onError: (e) => {
      setProgress(null)
      setFailure(explainError(isStepUpCancelled(e) ? { code: 'step_up_cancelled' } : (e as { status?: number; code?: string; message?: string })))
    },
  })

  const sign = useMutation({
    mutationFn: async () => {
      const sg = signer as SignerInfo
      const enc = await encryptPassphrase(password, sg.key_n, sg.key_e)
      return createSignJob({
        version: sg.main_version ?? '',
        notes: (notes ?? sg.suggested_notes ?? '').trim(),
        use_for_new_installs: useForNew,
        publish_setup: publishSetup,
        enc_passphrase: enc,
        key_id: sg.key_id,
      })
    },
    onSuccess: (j) => {
      setPassword('')
      setFailure(null)
      setJobId(j.id)
      setStage('working')
      qc.setQueryData<SigningStatus>(SIGNING_QUERY_KEY, (old) => (old ? { ...old, job: j } : old))
      void qc.invalidateQueries({ queryKey: SIGNING_QUERY_KEY })
    },
    onError: (e) => setFailure(explainError(isStepUpCancelled(e) ? { code: 'step_up_cancelled' } : (e as { status?: number; code?: string; message?: string }))),
  })

  const cancelJob = useMutation({
    mutationFn: (id: number) => cancelSignJob(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: SIGNING_QUERY_KEY }),
    onError: (e) => setFailure(explainError(e as { status?: number; code?: string; message?: string })),
  })
  const unpair = useMutation({
    mutationFn: unpairSigner,
    onSuccess: (st) => {
      qc.setQueryData(SIGNING_QUERY_KEY, st)
      setConfirmUnpair(false)
      toast.success('Orbit PC unpaired. It can no longer sign.')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setFailure(explainError(e as { status?: number; code?: string; message?: string }))
    },
  })

  const close = () => {
    abort.current?.abort()
    onClose()
  }
  const goBack = (to: UploadStage) => {
    setResumeOk(false)
    setFailure(null)
    setJobId(null)
    setStage(to)
  }
  const pickFile = (f: File | null) => {
    setFile(f)
    setFailure(null)
    setFileError(f ? validateReleaseFile(f, maxBytes) : null)
  }
  const startUpload = () => {
    const problem = validateReleaseFile(file, maxBytes)
    setFileError(problem)
    if (problem) return
    setFailure(null)
    setStage('working')
    upload.mutate()
  }
  const next = () => {
    setFailure(null)
    if (mode === 'file') return startUpload()
    setStage(stageAfterChoice('build', s))
  }
  const blocker = buildBlocker(s)
  const needsPassword = signer?.key_has_passphrase !== false
  const passwordBlocker = needsPassword && !password ? 'Type the signing password.' : password.length > MAX_PASSWORD ? `At most ${MAX_PASSWORD} characters.` : null
  const submitPassword = (e: FormEvent) => {
    e.preventDefault()
    if (passwordBlocker || sign.isPending) return
    setFailure(null)
    sign.mutate()
  }

  // The finished upload (either way) as one record for the Done step.
  const done: { version: string; keyId: string; sha: string; canRoll: boolean; newInstalls: string | null; usedForNew: boolean; message: string } | null =
    mode === 'file' && fileResult
      ? {
          version: fileResult.version,
          keyId: fileResult.key_id,
          sha: fileResult.installer_sha256,
          canRoll: !!fileResult.can_roll_out,
          newInstalls: fileResult.new_installs_version ?? null,
          usedForNew: false,
          message: fileResult.message,
        }
      : mode === 'build' && job?.state === 'done' && job.result
        ? {
            version: job.result.version,
            keyId: job.result.key_id,
            sha: job.result.installer_sha256,
            canRoll: true,
            newInstalls: job.result.used_for_new_installs ? job.result.version : null,
            usedForNew: job.result.used_for_new_installs,
            message: `PC Helper ${job.result.version} is signed and uploaded.`,
          }
        : null

  if (rolling) return <RollOutDialog version={rolling} onClose={close} onBack={() => setRolling(null)} />

  const pct = progress && progress.total ? Math.round((progress.loaded / progress.total) * 100) : 0
  const named = file ? versionFromFileName(file.name) : null
  const stageNow: UploadStage = view
  const uploading = mode === 'file' && view === 'working' && upload.isPending

  let footer: ReactNode
  if (stageNow === 'what')
    footer = (
      <>
        <Button onClick={close}>Cancel</Button>
        <Button variant="primary" icon={mode === 'file' ? <Upload /> : <ChevronRight />} onClick={next} disabled={mode === 'build' && !!blocker}>
          {mode === 'file' ? 'Upload' : 'Next'}
        </Button>
      </>
    )
  else if (stageNow === 'pair') footer = <Button onClick={() => goBack('what')}>Back</Button>
  else if (stageNow === 'password')
    footer = (
      <>
        <Button onClick={() => goBack('what')}>Back</Button>
        <Button variant="primary" type="submit" form="upload-release-sign" icon={<Hammer />} loading={sign.isPending} disabled={!!passwordBlocker || !!blocker}>
          Build and sign
        </Button>
      </>
    )
  else if (stageNow === 'working' && shown)
    footer = (
      <>
        <Button onClick={() => goBack('what')}>Back</Button>
        <Button
          variant="primary"
          icon={<RotateCcw />}
          onClick={() => {
            if (mode === 'file' && file) startUpload()
            else goBack(signerReady(s) ? 'password' : 'what')
          }}
        >
          Try again
        </Button>
      </>
    )
  else if (stageNow === 'working')
    footer = uploading ? (
      <Button onClick={close}>Stop upload</Button>
    ) : jobActive && job ? (
      <Button icon={<X />} loading={cancelJob.isPending} disabled={job.cancel_requested} onClick={() => cancelJob.mutate(job.id)}>
        {job.cancel_requested ? 'Stopping after this step…' : job.state === 'waiting' ? 'Cancel' : 'Stop after this step'}
      </Button>
    ) : (
      <Button onClick={close}>Close</Button>
    )
  else
    footer = done?.canRoll ? (
      // Request 142: an upload alone changes nothing on the PCs; the admin chooses what happens next.
      <>
        <Button onClick={close}>Upload only</Button>
        <Button variant="primary" icon={<Rocket />} onClick={() => setRolling(done.version)}>
          Roll out to all PCs
        </Button>
      </>
    ) : (
      <Button variant="primary" onClick={close}>
        Done
      </Button>
    )

  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? close() : undefined)}
      size="detail"
      title="Upload release"
      description={`${stepCounter(mode, stageNow)}. ${stageNow === 'done' ? 'Finished.' : RELEASE_HELP}`}
      footer={footer}
    >
      <div className="flex flex-col gap-4" aria-live="polite">
        {stageNow === 'what' ? (
          <>
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-sm font-medium text-text">What to publish</legend>
              <Choice checked={mode === 'build'} onChange={() => { setMode('build'); setFailure(null) }} title="Build and sign the newest PC Helper">
                No file needed: the Orbit PC builds it from the latest code and signs it.
              </Choice>
              <Choice checked={mode === 'file'} onChange={() => { setMode('file'); setFailure(null) }} title="Upload a signed release file">
                A Orbit-Release-&lt;version&gt;.zip that was built and signed on the Orbit PC.
              </Choice>
            </fieldset>
            {mode === 'build' ? (
              <div className="flex flex-col gap-2 text-sm">
                {q.isError ? (
                  <ErrorLine failure={explainError(q.error as { status?: number; code?: string; message?: string })} />
                ) : !s ? (
                  <p className="text-muted">Checking the Orbit PC…</p>
                ) : !signer ? (
                  <p className="text-muted">The Orbit PC is not paired yet. The next step does that once.</p>
                ) : (
                  <>
                    <p className="flex flex-wrap items-center gap-x-2 text-text">
                      {signer.main_version ? (
                        signer.main_version_released ? null : (
                          <>
                            <Check className="size-4 text-ok" aria-hidden /> PC Helper <span className="font-mono">{signer.main_version}</span> is ready to build.
                          </>
                        )
                      ) : null}
                      {!signer.online ? <span className="text-warn">The Orbit PC's signer is not running now.</span> : null}
                    </p>
                    {blocker ? <ErrorLine failure={{ message: blocker, back: 'what' }} /> : null}
                    {signer.problem ? (
                      <Banner kind="warn" icon={<AlertTriangle />} title="The Orbit PC reports a problem">
                        {signer.problem}
                      </Banner>
                    ) : null}
                    <div>
                      <Button size="sm" variant="ghost" icon={<Unlink />} onClick={() => setConfirmUnpair(true)}>
                        Unpair the Orbit PC
                      </Button>
                    </div>
                  </>
                )}
              </div>
            ) : (
              <Field
                label="Release file"
                error={fileError ?? undefined}
                help={
                  file
                    ? `${file.name} · ${formatSize(file.size)}${named ? ` · agent ${named}` : ''}`
                    : `Orbit-Release-<version>.zip, at most ${Math.round(maxBytes / 1024 / 1024)} MB`
                }
              >
                {(p) => (
                  <input
                    {...p}
                    type="file"
                    accept=".zip,application/zip"
                    onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
                    className="block w-full text-sm text-muted file:mr-3 file:h-8 file:cursor-pointer file:rounded-md file:border file:border-border-strong file:bg-surface file:px-3 file:text-base file:font-medium file:text-text hover:file:bg-surface-2"
                  />
                )}
              </Field>
            )}
            {shown ? <ErrorLine failure={shown} /> : null}
            {confirmUnpair ? (
              <Banner kind="warn" icon={<Unlink />} title="Unpair the Orbit PC?">
                <span className="mb-2 block">It can no longer sign until it is paired again.</span>
                <span className="flex gap-2">
                  <Button size="sm" onClick={() => setConfirmUnpair(false)}>
                    Keep it
                  </Button>
                  <Button size="sm" variant="danger-solid" loading={unpair.isPending} onClick={() => unpair.mutate()}>
                    Unpair
                  </Button>
                </span>
              </Banner>
            ) : null}
          </>
        ) : null}

        {stageNow === 'pair' ? (
          <div className="flex flex-col gap-3">
            {!signer ? (
              <p className="text-sm text-text">The Orbit PC is not paired yet. Pair it once; after that, publishing is just the signing password.</p>
            ) : (
              <Banner kind="warn" icon={<AlertTriangle />} title="The Orbit PC's signer is not running">
                Sign in to the Orbit PC as {signer.user_name || 'the operator'}, so the signer runs (it starts at logon). This window continues by itself.
              </Banner>
            )}
            {!signer ? <PairPanel /> : <SignerFacts signer={signer} />}
            <p className="flex items-center gap-2 text-sm text-muted" role="status">
              <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
              Waiting for the Orbit PC…
            </p>
          </div>
        ) : null}

        {stageNow === 'password' ? (
          <form id="upload-release-sign" className="flex flex-col gap-4" onSubmit={submitPassword} noValidate>
            <p className="text-sm text-text">
              Build and sign PC Helper <span className="font-mono font-medium">{signer?.main_version ?? ''}</span> on the Orbit PC.
            </p>
            <Field
              label="Signing password"
              error={password.length > MAX_PASSWORD ? `At most ${MAX_PASSWORD} characters` : null}
              help={
                signer?.key_has_passphrase === false
                  ? 'The signing key has no password: leave this empty.'
                  : 'The password of the signing key. It is encrypted in this browser for the Orbit PC; the Orbit server never sees it.'
              }
            >
              {(p) => (
                <PasswordInput
                  {...p}
                  value={password}
                  autoComplete="off"
                  spellCheck={false}
                  autoFocus
                  disabled={sign.isPending}
                  onChange={(e) => {
                    setPassword(e.target.value)
                    setFailure(null)
                  }}
                />
              )}
            </Field>
            <div className="flex flex-col gap-2">
              <button
                type="button"
                onClick={() => setMore((v) => !v)}
                aria-expanded={more}
                className="flex w-fit items-center gap-1 rounded-sm text-sm text-muted hover:text-text"
              >
                <ChevronRight className={`size-4 transition-transform motion-reduce:transition-none ${more ? 'rotate-90' : ''}`} aria-hidden />
                More options
              </button>
              {more ? (
                <div className="flex flex-col gap-3 rounded-md border border-border p-3">
                  <Checkbox checked={useForNew} onCheckedChange={setUseForNew} label="Use for new installs" description="Install agent, 1-hour links and Orbit Setup give this version." />
                  <Checkbox
                    checked={publishSetup}
                    onCheckedChange={setPublishSetup}
                    label="Build Orbit Setup and update the download page"
                    description="Put the new Orbit Setup on the Orbit server and on the public download page."
                  />
                  <Field label="Notes" help="What changed, shown with the release. Prefilled from the newest change to the PC Helper.">
                    {(p) => (
                      <textarea
                        {...p}
                        value={notes ?? signer?.suggested_notes ?? ''}
                        maxLength={2000}
                        rows={3}
                        onChange={(e) => setNotes(e.target.value)}
                        className="w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-1.5 text-base text-text placeholder:text-subtle hover:border-muted focus-visible:border-ring dark:bg-surface-2"
                      />
                    )}
                  </Field>
                </div>
              ) : null}
            </div>
            <p className="text-xs text-subtle">Orbit may then ask you to &quot;Confirm it&apos;s you&quot; (your admin password), if you have not done that a few minutes ago. Building takes a few minutes.</p>
            {shown ? <ErrorLine failure={shown} /> : null}
            {passwordBlocker && !shown ? <p className="text-xs text-subtle">{passwordBlocker}</p> : null}
          </form>
        ) : null}

        {stageNow === 'working' ? (
          <div className="flex flex-col gap-3">
            {mode === 'build' ? (
              job ? (
                <>
                  <p className="text-sm text-muted">
                    PC Helper <span className="font-mono text-text">{job.version}</span>
                  </p>
                  {job.state === 'waiting' ? (
                    <p className="flex items-center gap-2 text-sm text-muted" role="status">
                      <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
                      Waiting for the signer on the Orbit PC to pick it up…
                    </p>
                  ) : null}
                  <StepList job={job} />
                </>
              ) : (
                <p className="flex items-center gap-2 text-sm text-muted" role="status">
                  <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
                  Starting…
                </p>
              )
            ) : progress ? (
              <div className="flex flex-col gap-1.5">
                <div role="progressbar" aria-label="Upload progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} className="h-2 w-full overflow-hidden rounded-sm bg-surface-3">
                  <div className="h-full bg-primary transition-[width] duration-[120ms]" style={{ width: `${pct}%` }} />
                </div>
                <p className="text-xs text-muted">{pct < 100 ? `${formatSize(progress.loaded)} of ${formatSize(progress.total)} (${pct}%)` : 'Checking the signatures on the server…'}</p>
              </div>
            ) : upload.isPending ? (
              <p className="flex items-center gap-2 text-sm text-muted" role="status">
                <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
                Waiting for you to confirm it&apos;s you…
              </p>
            ) : null}
            {shown ? <ErrorLine failure={shown} /> : null}
          </div>
        ) : null}

        {stageNow === 'done' && done ? (
          <>
            <div role="status" className="flex flex-col gap-1 rounded-md border border-border bg-ok-soft px-3 py-2.5 text-sm text-text">
              <p className="flex items-center gap-1.5 font-medium">
                <Check className="size-4 shrink-0 text-ok" aria-hidden />
                {done.message}
              </p>
              <p className="text-xs text-muted">
                Signed with key <span className="font-mono">{done.keyId}</span> · installer SHA-256 <span className="font-mono">{shortHash(done.sha)}</span>
              </p>
            </div>
            {mode === 'build' && job ? <StepList job={job} /> : null}
            {done.canRoll ? (
              <p className="text-sm text-muted">
                {done.usedForNew ? (
                  <>
                    New installs already get {done.version}. <span className="font-medium text-text">Roll out to all PCs</span> also lets automatic updates take it to every PC, pilot devices first.{' '}
                    <span className="font-medium text-text">Upload only</span> leaves the PCs as they are.
                  </>
                ) : (
                  <>
                    <span className="font-medium text-text">Upload only</span> keeps everything as it is: new installs and automatic updates stay on{' '}
                    <span className="font-mono">{done.newInstalls ?? 'the version they have'}</span>. <span className="font-medium text-text">Roll out to all PCs</span> makes {done.version} the
                    version for new installs and lets automatic updates take it to every PC, pilot devices first.
                  </>
                )}
              </p>
            ) : null}
          </>
        ) : null}
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- roll out

/** "Roll out to all PCs" (request 142): how many PCs, trading PCs after the close, the pauses, pilot → all. */
export function RollOutDialog({ version, onClose, onBack }: { version: string; onClose: () => void; onBack: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const preview = useQuery({ queryKey: ['agent-roll-out', version], queryFn: () => rollOutPreview(version), staleTime: 0 })
  const go = useMutation({
    mutationFn: () => rollOut(version),
    onSuccess: (r) => {
      toast.success(r.message)
      refreshLists(qc)
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(explainError(e as { status?: number; code?: string; message?: string }).message)
    },
  })
  const p = preview.data
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      title={`Roll out ${version} to all PCs?`}
      footer={
        <>
          <Button onClick={onBack}>Back</Button>
          <Button variant="primary" icon={<Rocket />} onClick={() => go.mutate()} loading={go.isPending} disabled={!p?.ready}>
            Roll out to all PCs
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-sm">
        {preview.isLoading ? <p className="text-muted">Counting the PCs…</p> : null}
        {preview.isError ? (
          <p role="alert" className="text-crit">
            {explainError(preview.error as { status?: number; code?: string; message?: string }).message}
          </p>
        ) : null}
        {p && !p.ready ? (
          <Banner kind="warn" icon={<AlertTriangle />} title="It can't be rolled out">
            {p.why_not}
          </Banner>
        ) : null}
        {p?.ready ? (
          <ul className="flex list-disc flex-col gap-1.5 pl-5 text-text" aria-label="What happens">
            {rollOutLines(p).map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        ) : null}
        <p className="text-xs text-subtle">Orbit asks “Confirm it’s you” first. Nothing restarts a PC.</p>
        {error ? (
          <p role="alert" className="flex items-start gap-1.5 text-crit">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
