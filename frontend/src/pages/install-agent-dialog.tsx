import { useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { AlertTriangle, Check, ChevronDown, Copy, Download, KeyRound, Link2, PackagePlus, RefreshCw, Rocket } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { formatSize } from '@/lib/agent-updates'
import { clockTime } from '@/lib/format'
import {
  copyText,
  INSTALL_OK_LINE,
  installCommands,
  installerFilename,
  linkUrl,
  linuxInstallerDownloadUrl,
  linuxInstallerLink,
  networkCheckCommands,
  orbitAddressesFor,
  zabbixPortFor,
} from '@/lib/install-agent'
import { cleanCaPem, linuxInstallCommands, linuxInstallerFilename, linuxNetworkCheckCommands } from '@/lib/linux'
import { SETUP_EXE_URL, setupApi, setupSteps } from '@/lib/setup'
import { isRdpOnly } from '@/lib/status'
import type { DiscoveredBy, OsFamily } from '@/lib/types'
import { Button, type ButtonProps } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/feedback'
import { Input } from '@/components/ui/form'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Mono } from '@/components/domain'
import { PushInstallWay } from './push-install-dialog'

/** The PC the dialog is for (a device without the agent). Without one it explains the steps for any PC. */
export interface InstallTarget {
  id: number
  hostname: string
  primary_ip: string | null
  discovered_by?: DiscoveredBy
  branch_name?: string | null
  room_name?: string | null
  /** A Linux device (or one the network scan thinks is Linux) opens on the Linux tab. */
  os_family?: OsFamily | null
  guessed_kind?: string | null
}

/** A command in a box with a Copy button. The text wraps, so the dialog never scrolls sideways. */
function CommandLine({ command, what }: { command: string; what: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const ref = useRef<HTMLDivElement>(null)
  const copy = async () => {
    const ok = await copyText(command, ref.current)
    setState(ok ? 'copied' : 'failed')
    if (ok) setTimeout(() => setState('idle'), 2000)
  }
  return (
    <div ref={ref} className="flex flex-col gap-1">
      <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 whitespace-pre-wrap rounded-md border border-border bg-surface-2 px-2.5 py-1.5 font-mono text-[12.5px] leading-5 text-text [overflow-wrap:anywhere]">
          {command}
        </code>
        <Button size="sm" icon={state === 'copied' ? <Check /> : <Copy />} aria-label={`Copy ${what}`} onClick={() => void copy()}>
          {state === 'copied' ? 'Copied' : 'Copy'}
        </Button>
      </div>
      {state === 'failed' ? (
        <p role="alert" className="text-xs text-crit">
          Could not copy. Select the text and copy it by hand.
        </p>
      ) : null}
    </div>
  )
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span aria-hidden className="flex size-6 shrink-0 items-center justify-center rounded-sm bg-surface-3 text-xs font-semibold text-text">
        {n}
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3 className="text-base font-medium text-text">
          <span className="sr-only">Step {n}: </span>
          {title}
        </h3>
        <div className="flex flex-col gap-2 text-sm text-muted">{children}</div>
      </div>
    </li>
  )
}

/** Saves a file from a same-origin URL (the session cookie goes along), like "Open RDP" does. */
function saveFrom(url: string, filename: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
}

function InstallerStep({ target }: { target?: InstallTarget | null }) {
  const info = useQuery({ queryKey: ['agent-installer'], queryFn: api.agentInstaller, staleTime: 30_000 })
  const [link, setLink] = useState<{ url: string; expires: string; copied: boolean } | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const make = useMutation({
    mutationFn: () => api.agentInstallerLink(target?.id),
    onSuccess: async (l) => {
      const url = linkUrl(l.url, window.location, target?.primary_ip)
      const copied = await copyText(url, box.current)
      setLink({ url, expires: l.expires_at, copied })
    },
  })

  if (info.isLoading) return <Skeleton className="h-8 w-64" />
  if (info.isError || !info.data)
    return (
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-crit">
          Could not check the installer: {info.error instanceof Error ? info.error.message : 'unknown error'}
        </span>
        <Button size="sm" icon={<RefreshCw />} onClick={() => void info.refetch()}>
          Retry
        </Button>
      </div>
    )
  const d = info.data
  if (!d.available || !d.version || !d.filename)
    return (
      <div className="flex flex-col gap-2 rounded-md border border-warn-dot bg-warn-soft px-3 py-2.5 text-text">
        <p className="flex items-center gap-1.5 font-medium">
          <AlertTriangle className="size-4 shrink-0 text-warn" aria-hidden />
          No installer on the Orbit server yet
        </p>
        <p>
          {d.reason ?? 'The operator uploads it from the host PC.'} On the host PC, in the Orbit folder, the operator builds
          a signed release, which a super admin uploads in Admin → Agent updates:
        </p>
        <CommandLine command=".\infra\tools\New-OrbitRelease.ps1" what="the release command" />
        <p className="text-xs text-subtle">Until then, copy the zip to the PC by hand (USB stick or a shared folder).</p>
      </div>
    )

  return (
    <div ref={box} className="flex flex-col gap-2">
      {d.warning ? (
        <p role="note" className="flex items-start gap-1.5 text-xs text-warn">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {d.warning}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button
          variant="primary"
          icon={<Download />}
          className="h-auto min-h-8 whitespace-normal py-1.5 text-left"
          onClick={() => saveFrom(api.agentInstallerDownloadUrl(target?.id), d.filename ?? installerFilename(d.version))}
        >
          Download installer ({d.version}
          {d.size_bytes ? `, ${formatSize(d.size_bytes)}` : ''})
        </Button>
        <Button icon={<Link2 />} loading={make.isPending} onClick={() => make.mutate()}>
          Copy 1-hour link
        </Button>
      </div>
      {make.isError ? (
        <p role="alert" className="text-xs text-crit">
          {make.error instanceof Error ? make.error.message : 'Could not make the link'}
        </p>
      ) : null}
      {link ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="install-agent-link" className="text-sm font-medium text-text">
            Link for the PC
          </label>
          <Input
            id="install-agent-link"
            readOnly
            value={link.url}
            className="font-mono text-[12.5px]"
            onFocus={(e) => e.currentTarget.select()}
            aria-describedby="install-agent-link-help"
          />
          <p id="install-agent-link-help" aria-live="polite" className="text-xs text-subtle">
            {link.copied ? 'Copied. ' : 'Select it and copy it by hand. '}
            It works for 1 hour, until {clockTime(link.expires)}, without signing in.
          </p>
        </div>
      ) : null}
      <p>
        Download it here and copy the zip into the Downloads folder on the PC, or open the 1-hour link in a browser on
        the PC (it saves to Downloads there).
      </p>
      <p className="text-xs text-subtle">
        The first time, the browser on the PC warns about the certificate, because the PC doesn't trust Orbit yet (the
        installer adds that). Choose <span className="font-medium text-muted">Advanced → Continue</span>.
      </p>
    </div>
  )
}

/**
 * The easy way (Phase 2b): the PC opens Orbit's download page, runs Orbit Setup and types an install code (unless the
 * install code switch is off). The PC then lands on Pending with its name, room and the user's consent filled in.
 */
function OrbitSetupWay({ target, onClose }: { target?: InstallTarget | null; onClose: () => void }) {
  // The page address for that PC's own LAN (a new PC has no "orbit" hosts entry yet).
  const page = linkUrl('/get', window.location, target?.primary_ip)
  // The install code switch (Admin → Install codes): off = Orbit Setup asks for no code, a code only preselects a room.
  const settings = useQuery({ queryKey: ['install-code-settings'], queryFn: setupApi.settings, staleTime: 30_000 })
  const steps = setupSteps(settings.data?.require_code)
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const box = useRef<HTMLDivElement>(null)
  const copy = async () => {
    const ok = await copyText(page, box.current)
    setState(ok ? 'copied' : 'failed')
    if (ok) setTimeout(() => setState('idle'), 2000)
  }
  return (
    <section aria-labelledby="orbit-setup-way" ref={box} className="flex flex-col gap-3 rounded-lg border border-border bg-surface-2 p-4">
      <h3 id="orbit-setup-way" className="flex items-center gap-2 text-base font-semibold text-text">
        <Rocket className="size-4 text-primary" aria-hidden />
        Use Orbit Setup (recommended)
      </h3>
      <ol className="flex list-decimal flex-col gap-1 pl-5 text-sm text-muted">
        <li>{steps.code}</li>
        <li>
          On {target ? <Mono className="text-text">{target.hostname}</Mono> : 'the PC'}, open the download page, {steps.run}
        </li>
        <li>The PC appears under Pending with those details. Approve it there.</li>
      </ol>
      <div className="flex flex-col gap-1">
        <label htmlFor="orbit-setup-page" className="text-sm font-medium text-text">
          Download page for the PC
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <Input
            id="orbit-setup-page"
            readOnly
            value={page}
            className="min-w-0 flex-1 basis-56 font-mono text-[12.5px]"
            onFocus={(e) => e.currentTarget.select()}
          />
          <Button size="sm" icon={state === 'copied' ? <Check /> : <Copy />} aria-label="Copy the download page address" onClick={() => void copy()}>
            {state === 'copied' ? 'Copied' : 'Copy'}
          </Button>
        </div>
        {state === 'failed' ? (
          <p role="alert" className="text-xs text-crit">
            Could not copy. Select the text and copy it by hand.
          </p>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Link
          to="/admin/install-codes"
          onClick={onClose}
          className={
            steps.codeOptional
              ? 'inline-flex h-8 items-center gap-2 rounded-md border border-border-strong bg-surface px-3 text-base font-medium text-text hover:bg-surface-2'
              : 'inline-flex h-8 items-center gap-2 rounded-md bg-primary px-3 text-base font-medium text-on-primary hover:bg-primary-hover'
          }
        >
          <KeyRound className="size-4" aria-hidden />
          {steps.button}
        </Link>
        <a
          href={SETUP_EXE_URL}
          className="inline-flex h-8 items-center gap-2 rounded-md border border-border-strong bg-surface px-3 text-base font-medium text-text hover:bg-surface-2"
        >
          <Download className="size-4" aria-hidden />
          Orbit Setup for a pendrive
        </a>
      </div>
    </section>
  )
}

export function InstallAgentDialog({
  open,
  onOpenChange,
  target,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  target?: InstallTarget | null
}) {
  // The PowerShell way is for IT: folded away under "Advanced".
  const [advanced, setAdvanced] = useState(false)
  // Windows first, unless the device is (or looks like) a Linux machine.
  const linuxTarget = target?.os_family === 'linux' || target?.guessed_kind === 'linux'

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="detail"
      title={target ? `Install the Orbit agent on ${target.hostname}` : 'Install the Orbit agent on a PC'}
      description="You need an administrator account on that PC (Windows) or sudo (Linux)."
      footer={<Button onClick={() => onOpenChange(false)}>Close</Button>}
    >
      <Tabs defaultValue={linuxTarget ? 'linux' : 'windows'}>
        <TabsList>
          <TabsTrigger value="windows">Windows</TabsTrigger>
          <TabsTrigger value="linux">Linux</TabsTrigger>
        </TabsList>
        <TabsContent value="windows" className="mt-4 flex flex-col gap-4">
          <OrbitSetupWay target={target} onClose={() => onOpenChange(false)} />
          <PushInstallWay initialTargets={target?.primary_ip ? [target.primary_ip] : undefined} />
          <div className="rounded-lg border border-border">
            <button
              type="button"
              aria-expanded={advanced}
              aria-controls="install-advanced"
              onClick={() => setAdvanced((v) => !v)}
              className="flex w-full items-center gap-2 rounded-lg px-4 py-3 text-left text-base font-medium text-text hover:bg-surface-2"
            >
              <span className="flex-1">Advanced: install with PowerShell</span>
              <ChevronDown className={advanced ? 'size-4 rotate-180 text-subtle transition-transform' : 'size-4 text-subtle transition-transform'} aria-hidden />
            </button>
            {advanced ? (
              <div id="install-advanced" className="border-t border-border px-4 py-4">
                <PowerShellSteps target={target} onClose={() => onOpenChange(false)} />
              </div>
            ) : null}
          </div>
        </TabsContent>
        <TabsContent value="linux" className="mt-4">
          <LinuxSteps target={target} onClose={() => onOpenChange(false)} />
        </TabsContent>
      </Tabs>
    </Dialog>
  )
}

/**
 * The Linux way (Ubuntu / Debian, Red Hat / Rocky / Alma / Fedora, SUSE): the Orbit-Agent-Linux tarball from the
 * server, three lines in a terminal with sudo. infra/tools/New-OrbitLinuxInstaller.ps1 builds and uploads it.
 */
function LinuxSteps({ target, onClose }: { target?: InstallTarget | null; onClose: () => void }) {
  const info = useQuery({ queryKey: ['agent-installer'], queryFn: api.agentInstaller, staleTime: 30_000 })
  const lx = info.data?.linux ?? null
  const filename = lx?.filename ?? linuxInstallerFilename(lx?.version)
  const ip = target?.primary_ip ?? null
  const addresses = orbitAddressesFor(ip)
  const checks = linuxNetworkCheckCommands(addresses, zabbixPortFor(window.location.port))
  const [link, setLink] = useState<{ url: string; expires: string; copied: boolean } | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const make = useMutation({
    mutationFn: () => linuxInstallerLink(target?.id),
    onSuccess: async (l) => {
      const url = linkUrl(l.url, window.location, ip)
      const copied = await copyText(url, box.current)
      setLink({ url, expires: l.expires_at, copied })
    },
  })
  const available = !!(lx?.available && lx.version && lx.filename)
  // The 1-hour link is offered only when the download can be pinned to the Orbit root CA (never curl -k; C11).
  const canLink = available && !!cleanCaPem(lx?.root_ca_pem) && !!lx?.sha256
  const lines = linuxInstallCommands(filename, canLink ? (link?.url ?? null) : null, available ? (lx?.sha256 ?? null) : null, {
    caPem: lx?.root_ca_pem,
    siteName: lx?.site_name,
  })
  const oneBlock = lines.length === 1
  return (
    <ol className="flex flex-col gap-5">
      <Step n={1} title="Check the network">
        <p>
          On {target ? <Mono className="text-text">{target.hostname}</Mono> : 'the Linux device'}, open a terminal and run{' '}
          {checks.length > 1 ? 'both lines' : 'this line'}:
        </p>
        {checks.map((command, i) => (
          <CommandLine
            key={command}
            command={command}
            what={checks.length > 1 ? `the Linux network check command for ${addresses[i]}` : 'the Linux network check command'}
          />
        ))}
        <p className="text-xs text-subtle">
          {checks.length > 1 ? 'At least one must print' : 'It must print'} <Mono>Orbit reachable</Mono>. Nothing printed means the
          device can't reach Orbit yet: ask IT to add the firewall allow rule.
        </p>
      </Step>
      <Step n={2} title="Get the Linux installer">
        {info.isLoading ? (
          <Skeleton className="h-8 w-64" />
        ) : !available ? (
          <div className="flex flex-col gap-2 rounded-md border border-warn-dot bg-warn-soft px-3 py-2.5 text-text">
            <p className="flex items-center gap-1.5 font-medium">
              <AlertTriangle className="size-4 shrink-0 text-warn" aria-hidden />
              No Linux installer on the Orbit server yet
            </p>
            <p>{lx?.reason ?? 'The operator builds it on the host PC and uploads it:'}</p>
            <CommandLine command=".\infra\tools\New-OrbitLinuxInstaller.ps1 -Upload" what="the Linux installer command" />
          </div>
        ) : (
          <div ref={box} className="flex flex-col gap-2">
            <div className="flex flex-wrap gap-2">
              <Button
                variant="primary"
                icon={<Download />}
                className="h-auto min-h-8 whitespace-normal py-1.5 text-left"
                onClick={() => saveFrom(linuxInstallerDownloadUrl(target?.id), filename)}
              >
                Download Linux installer ({lx?.version}
                {lx?.size_bytes ? `, ${formatSize(lx.size_bytes)}` : ''})
              </Button>
              {canLink ? (
                <Button icon={<Link2 />} loading={make.isPending} onClick={() => make.mutate()}>
                  Copy 1-hour link
                </Button>
              ) : null}
            </div>
            {make.isError ? (
              <p role="alert" className="text-xs text-crit">
                {make.error instanceof Error ? make.error.message : 'Could not make the link'}
              </p>
            ) : null}
            {link && canLink ? (
              <p aria-live="polite" className="text-xs text-subtle">
                {link.copied ? 'Link copied. ' : ''}The download block below uses it; it works for 1 hour, until{' '}
                {clockTime(link.expires)}, without signing in.
              </p>
            ) : canLink ? (
              <p>Make a 1-hour link to download it on the device itself, or copy the file there by hand (scp or a USB stick).</p>
            ) : (
              <p>Copy the file to the device by hand (scp or a USB stick). This installer has no Orbit certificate to check a download with.</p>
            )}
          </div>
        )}
      </Step>
      <Step n={3} title="Install it with sudo">
        {oneBlock ? (
          <p>
            Paste this block into the terminal. It works in a private temporary folder, checks the download against the
            Orbit certificate and its SHA-256, installs, and stops at the first error. sudo asks for your password.
          </p>
        ) : (
          <p>In the folder with the installer, run these lines one at a time:</p>
        )}
        {lines.map((c, i) => (
          <div key={c.label} className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted">
              {i + 1}. {c.label}
            </span>
            <CommandLine command={c.command} what={`Linux line ${i + 1}: ${c.label.toLowerCase()}`} />
          </div>
        ))}
        <p className="text-xs text-subtle">
          The check must print <Mono>OK</Mono>; nothing is installed when it doesn't. On a device that already has Orbit,
          the same steps upgrade it.
        </p>
      </Step>
      <Step n={4} title="Approve it on the dashboard">
        <p>
          Within about 2 minutes the device appears under{' '}
          <Link to="/pending" className="font-medium text-link hover:underline" onClick={onClose}>
            Pending
          </Link>{' '}
          (as a Linux PC or server). Approve it into a room.
        </p>
      </Step>
    </ol>
  )
}

/** The four PowerShell steps (before Orbit Setup, still there for IT). */
function PowerShellSteps({ target, onClose }: { target?: InstallTarget | null; onClose: () => void }) {
  const info = useQuery({ queryKey: ['agent-installer'], queryFn: api.agentInstaller, staleTime: 30_000 })
  const filename = info.data?.filename ?? installerFilename(info.data?.version)
  const httpsPort = window.location.port
  const ip = target?.primary_ip ?? null
  // One Orbit address when the PC is on one of the host's LANs, else both (Orbit can't tell which one it reaches).
  const addresses = orbitAddressesFor(ip)
  const checks = networkCheckCommands(ip, httpsPort)
  const rdpOnly = target ? isRdpOnly(target) : false
  const placed = rdpOnly && target?.room_name ? `${target.branch_name ? `${target.branch_name} → ` : ''}${target.room_name}` : null
  return (
    <ol className="flex flex-col gap-5">
      <Step n={1} title="Check the network">
        <p>
          On {target ? <Mono className="text-text">{target.hostname}</Mono> : 'the PC'}
          {ip ? (
            <>
              {' '}
              (last IP <Mono className="text-text">{ip}</Mono>)
            </>
          ) : null}
          , open PowerShell and run {checks.length > 1 ? 'both lines' : 'this line'}:
        </p>
        {checks.length > 1 ? (
          <p>
            {ip ? "This IP is not on one of Orbit's two networks" : "Orbit doesn't know this PC's network"}, so test both
            Orbit addresses. The agent uses the one that answers.
          </p>
        ) : null}
        {checks.map((command, i) => (
          <CommandLine
            key={command}
            command={command}
            what={checks.length > 1 ? `the network check command for ${addresses[i]}` : 'the network check command'}
          />
        ))}
        <p className="text-xs text-subtle">
          {checks.length > 1 ? 'At least one must show' : 'It must show'} <Mono>TcpTestSucceeded : True</Mono>.{' '}
          {checks.length > 1 ? 'False on both' : 'False'} means the PC can't reach Orbit yet: ask IT to add the firewall
          allow rule.
        </p>
      </Step>
      <Step n={2} title="Get the installer">
        <InstallerStep target={target} />
      </Step>
      <Step n={3} title="Install it as administrator">
        <p>Right-click Start, open Terminal (Admin) or Windows PowerShell (Admin), and run these lines one at a time:</p>
        {installCommands(filename).map((c, i) => (
          <div key={c.label} className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted">
              {i + 1}. {c.label}
            </span>
            <CommandLine command={c.command} what={`line ${i + 1}: ${c.label.toLowerCase()}`} />
          </div>
        ))}
        <p>
          The last line must be <Mono className="text-text">{INSTALL_OK_LINE}</Mono>. If the zip is not in the Downloads
          folder of this Windows user, change the path in the first line.
        </p>
      </Step>
      <Step n={4} title="Approve it on the dashboard">
        <p>
          Within about 2 minutes the PC appears under{' '}
          <Link to="/pending" className="font-medium text-link hover:underline" onClick={onClose}>
            Pending
          </Link>
          .{' '}
          {rdpOnly
            ? 'Approve it — it replaces this entry and keeps its RDP history.'
            : target
              ? 'Approve it into a room, then retire this old entry.'
              : 'Approve it into a room.'}
          {placed ? ` Pending suggests its room (${placed}).` : ''}
        </p>
      </Step>
    </ol>
  )
}

/** "Install agent" button + dialog; only for users who may install Orbit on PCs (devices.install). */
export function InstallAgentButton({
  target,
  label = 'Install agent',
  ...props
}: { target?: InstallTarget | null; label?: string } & Pick<ButtonProps, 'variant' | 'size' | 'className'>) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  if (!can('devices.install')) return null
  return (
    <>
      <Button icon={<PackagePlus />} onClick={() => setOpen(true)} {...props}>
        {label}
      </Button>
      {open ? <InstallAgentDialog open onOpenChange={setOpen} target={target} /> : null}
    </>
  )
}
