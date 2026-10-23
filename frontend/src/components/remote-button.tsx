// "Remote": a time-limited remote session (desktop, terminal, files) to this device through MeshCentral.
// The menu lists only what the user's rights allow (the server enforces the same). A started session opens in a new
// tab, and a small panel next to the button keeps it at hand: until when the link works, open it again, copy it, end
// it now. Without a MeshCentral link, or with the device off, the button looks disabled and tells why when pressed.
import { useEffect, useId, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import * as P from '@radix-ui/react-popover'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, CircleStop, Copy, ExternalLink, Eye, FolderOpen, Monitor, ScreenShare, SquareTerminal, Users, X } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { clockTime } from '@/lib/format'
import { copyText } from '@/lib/install-agent'
import {
  activeSessions,
  CERTIFICATE_HINT,
  consentText,
  remoteApi,
  remoteApplies,
  remoteBlocker,
  remoteOptions,
  screenChoices,
  sessionLabel,
  type RemoteOption,
  type RemoteSession,
  type ShadowInfo,
} from '@/lib/remote'
import { SetupThisPc } from '@/components/setup-this-pc'
import { openedByIp } from '@/lib/setup-this-pc'
import type { DeviceDetail } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { ScreenPicker, ShadowDialog } from './remote-sessions'

const ICONS: Record<RemoteOption['key'], typeof Monitor> = {
  desktop: Monitor,
  'desktop-view': Eye,
  terminal: SquareTerminal,
  files: FolderOpen,
}

const menuItem =
  'flex cursor-pointer select-none items-start gap-2 rounded-sm px-2 py-1.5 text-sm text-text outline-none data-[highlighted]:bg-surface-2'

const panel =
  'z-50 flex max-h-[var(--radix-popover-content-available-height)] w-80 max-w-[calc(100vw-32px)] flex-col overflow-y-auto rounded-md border border-border bg-surface text-sm text-text shadow-pop'

// The secondary small button look, for the "Open" link (a real link, so it also works when the browser blocked the tab).
const linkButton =
  'inline-flex h-7 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-border-strong bg-surface px-2.5 text-sm font-medium text-text transition-colors duration-[120ms] ease-out hover:bg-surface-2 [&_svg]:size-4 [&_svg]:shrink-0'

function PanelHeader({ title }: { title: string }) {
  return (
    <div className="flex items-center justify-between gap-2 border-b border-border py-1.5 pl-3 pr-1.5">
      <p className="min-w-0 truncate text-sm font-medium">{title}</p>
      <P.Close
        aria-label="Close"
        className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text [&_svg]:size-4"
      >
        <X aria-hidden />
      </P.Close>
    </div>
  )
}

/** The disabled look, with the reason one tap / Enter away (a disabled button could not tell it on touch screens).
 *  Also used by Screenshot, which runs through the same MeshCentral link (components/screenshot-button.tsx). */
export function UnavailableButton({
  reason,
  icon = <ScreenShare />,
  label = 'Remote',
  title = 'Remote control unavailable',
}: {
  reason: string
  icon?: ReactNode
  label?: string
  title?: string
}) {
  const descId = useId()
  return (
    <P.Root>
      <P.Trigger asChild>
        <Button icon={icon} aria-disabled="true" aria-describedby={descId} className="cursor-not-allowed opacity-50 hover:bg-surface">
          {label}
        </Button>
      </P.Trigger>
      <span id={descId} className="sr-only">
        {title}: {reason}
      </span>
      <P.Portal>
        <P.Content side="bottom" align="end" sideOffset={6} collisionPadding={16} aria-label={title} className={panel}>
          <PanelHeader title={title} />
          <p className="p-3 text-sm text-muted">{reason}</p>
        </P.Content>
      </P.Portal>
    </P.Root>
  )
}

export function RemoteButton({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const toast = useToast()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const options = remoteOptions(can)
  const [sessions, setSessions] = useState<RemoteSession[]>([])
  const [panelOpen, setPanelOpen] = useState(false)
  const [copied, setCopied] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now())
  const active = activeSessions(sessions, now)
  const noun = d.type === 'server' || d.type === 'rdp_server' ? 'server' : 'PC'
  // RDP servers and shared PCs: the console or one signed-in user's session for the desktop (components/remote-sessions.tsx).
  const [screen, setScreen] = useState('console')
  const [shadow, setShadow] = useState<ShadowInfo | null>(null)
  const choices = screenChoices(d, noun)
  // A session that ended since (the page refreshed) falls back to the console.
  const chosen = choices.find((c) => c.key === screen && !c.disabled) ?? null
  const sessionId = chosen?.sessionId ?? null
  // Can the desktop ask for a user's session here (tested MeshCentral version, Orbit's add-on)? Else console only.
  const view = useQuery({
    queryKey: ['remote-session-view'],
    queryFn: remoteApi.sessionView,
    enabled: choices.length > 0 && options.length > 0,
    staleTime: 5 * 60_000,
    retry: false,
  })
  const consoleOnly = view.data && !view.data.ready ? (view.data.reason ?? 'MeshCentral shows the console only') : null

  // Links end by themselves: drop them from the panel when they do.
  useEffect(() => {
    if (sessions.length === 0) return
    const t = setInterval(() => setNow(Date.now()), 15_000)
    return () => clearInterval(t)
  }, [sessions.length])

  const loadShadow = useMutation({
    mutationFn: (c: { sessionId: number; username: string }) =>
      remoteApi.shadow(d.id, { session_id: c.sessionId, session_user: c.username }),
    onSuccess: setShadow,
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not get the session'),
  })

  const start = useMutation({
    mutationFn: (o: RemoteOption) =>
      remoteApi.start(d.id, {
        kinds: o.kinds,
        view_only: o.viewOnly,
        ...(chosen && sessionId !== null && o.kinds.includes('desktop')
          ? { session_id: sessionId, session_user: chosen.username ?? '' }
          : {}),
      }),
    onSuccess: (s) => {
      window.open(s.url, '_blank', 'noopener,noreferrer')
      setNow(Date.now())
      setSessions((xs) => [s, ...activeSessions(xs)])
      setPanelOpen(true)
    },
    onError: (e) => {
      toast.error(e instanceof Error ? e.message : 'Could not start the remote session')
      // The link status may have changed (the PC went off): show the current one.
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
    },
  })

  const end = useMutation({
    mutationFn: (s: RemoteSession) => remoteApi.end(d.id, s.share_id ?? ''),
    onSuccess: (_, s) => {
      setSessions((xs) => xs.filter((x) => x.share_id !== s.share_id))
      toast.success('Remote session ended')
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not end the session'),
  })

  // No right, a device remote control never applies to, or a server seen only because it serves the user's branch.
  if (options.length === 0 || !remoteApplies(d) || d.view_only) return null
  const blocker = remoteBlocker(d)
  if (blocker && active.length === 0) {
    // O78: right after the server restarted Orbit is still reading MeshCentral's list: "checking", not an error.
    const checking = Boolean(d.remote.mesh?.checking || (d.remote_link?.applies && d.remote_link.checking))
    return checking ? (
      <UnavailableButton reason="Orbit just restarted and is reading the remote-control list. Try again in a minute." title="Checking remote control…" />
    ) : (
      <UnavailableButton reason={blocker} />
    )
  }

  const copy = async (s: RemoteSession) => {
    const ok = await copyText(s.url)
    if (ok) {
      setCopied(s.share_id ?? s.url)
      setTimeout(() => setCopied(null), 2000)
    } else toast.error('Could not copy. Use Open, or copy the link from the new tab.')
  }

  return (
    <P.Root open={panelOpen && active.length > 0} onOpenChange={setPanelOpen}>
      <P.Anchor asChild>
        <span className="inline-flex">
          <Dropdown.Root modal={false}>
            <Dropdown.Trigger asChild>
              <Button icon={<ScreenShare />} loading={start.isPending}>
                Remote
                {active.length > 0 ? <span className="text-xs font-normal text-muted">{active.length} open</span> : null}
                <ChevronDown className="text-subtle" aria-hidden />
              </Button>
            </Dropdown.Trigger>
            <Dropdown.Portal>
              <Dropdown.Content
                align="end"
                sideOffset={6}
                collisionPadding={16}
                // Scrolls when it is taller than the screen (a server with many signed-in users, phones); focusable,
                // so the scrolling works from the keyboard too.
                tabIndex={0}
                className="z-50 max-h-[var(--radix-dropdown-menu-content-available-height)] w-72 max-w-[calc(100vw-32px)] overflow-y-auto rounded-md border border-border bg-surface p-1 shadow-pop"
              >
                <Dropdown.Label className="px-2 pb-1 pt-1.5 text-xs font-medium text-muted">
                  Remote session to {d.hostname}
                </Dropdown.Label>
                {!blocker && choices.length > 0 ? (
                  <>
                    {consoleOnly ? (
                      // MeshCentral's version isn't the tested one, or Orbit's add-on is missing: the console only.
                      <div className="flex flex-col gap-1 px-2 pb-1 pt-1.5">
                        <StatusBadge status={{ kind: 'warn', label: 'Console only' }} />
                        <p className="text-xs text-muted">{consoleOnly}. Shadow this session still works.</p>
                      </div>
                    ) : null}
                    <ScreenPicker choices={choices} value={chosen?.key ?? 'console'} onChange={setScreen} />
                    <Dropdown.Separator className="my-1 h-px bg-border" />
                  </>
                ) : null}
                {blocker ? (
                  <p className="px-2 pb-1.5 text-xs text-muted">{blocker}</p>
                ) : (
                  options.map((o) => {
                    const Icon = ICONS[o.key]
                    const forSession = !!chosen && sessionId !== null && o.kinds.includes('desktop')
                    return (
                      <Dropdown.Item
                        key={o.key}
                        className={cn(menuItem, 'data-[disabled]:cursor-not-allowed data-[disabled]:text-muted')}
                        disabled={forSession && !!consoleOnly}
                        // Files open Orbit's own file explorer (pages/device-files.tsx); MeshCentral's page is a
                        // fallback link there.
                        onSelect={() => (o.key === 'files' ? navigate(`/devices/${d.id}/files`) : start.mutate(o))}
                      >
                        <Icon className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
                        <span className="flex min-w-0 flex-col">
                          <span>{o.label}</span>
                          <span className="text-xs text-subtle">{o.hint}</span>
                          {forSession && chosen ? (
                            <span className="mt-1 text-xs text-muted">
                              {consoleOnly ? 'Console only here: pick Console' : `Asks for ${chosen.label}'s session`}
                            </span>
                          ) : null}
                        </span>
                      </Dropdown.Item>
                    )
                  })
                )}
                {!blocker && chosen && sessionId !== null ? (
                  <Dropdown.Item
                    className={menuItem}
                    onSelect={() => loadShadow.mutate({ sessionId, username: chosen.username ?? chosen.label })}
                  >
                    <Users className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
                    <span className="flex min-w-0 flex-col">
                      <span>Shadow this session</span>
                      <span className="text-xs text-subtle">The Windows way (mstsc /shadow), if the desktop can't show it</span>
                    </span>
                  </Dropdown.Item>
                ) : null}
                {active.length > 0 ? (
                  <>
                    <Dropdown.Separator className="my-1 h-px bg-border" />
                    <Dropdown.Item className={menuItem} onSelect={() => setPanelOpen(true)}>
                      <ExternalLink className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
                      Open sessions ({active.length})
                    </Dropdown.Item>
                  </>
                ) : null}
              </Dropdown.Content>
            </Dropdown.Portal>
          </Dropdown.Root>
        </span>
      </P.Anchor>
      <P.Portal>
        <P.Content side="bottom" align="end" sideOffset={6} collisionPadding={16} aria-label="Remote session" className={panel}>
          <PanelHeader title={active.length > 1 ? `Remote sessions to ${d.hostname}` : `Remote session to ${d.hostname}`} />
          <div className="flex flex-col gap-3 p-3">
            {active.map((s) => {
              const id = s.share_id ?? s.url
              return (
                <div key={id} className="flex flex-col gap-2 rounded-md border border-border p-2.5">
                  <div>
                    <p className="font-medium">{sessionLabel(s)}</p>
                    <p className="text-xs text-muted">
                      Opened in a new tab. The link works until <span className="font-medium text-text">{clockTime(s.expires_at)}</span>;
                      the session ends then.
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <a href={s.url} target="_blank" rel="noopener noreferrer" className={linkButton}>
                      <ExternalLink aria-hidden />
                      Open
                    </a>
                    <Button size="sm" icon={copied === id ? <Check /> : <Copy />} onClick={() => void copy(s)}>
                      {copied === id ? 'Copied' : 'Copy link'}
                    </Button>
                    {s.share_id ? (
                      <Button
                        size="sm"
                        variant="danger"
                        icon={<CircleStop />}
                        loading={end.isPending && end.variables?.share_id === s.share_id}
                        onClick={() => end.mutate(s)}
                      >
                        End now
                      </Button>
                    ) : null}
                  </div>
                  {s.joined ? (
                    <p className="text-xs text-warn">Someone is already viewing {s.joined}: you join that screen.</p>
                  ) : null}
                  <p className={cn('text-xs', s.consent === 'none' ? 'text-subtle' : 'text-muted')}>
                    {consentText(s.consent, noun, s.session?.username)}
                  </p>
                </div>
              )
            })}
            {openedByIp() ? (
              <div className="rounded-md border border-warn-dot bg-warn-soft p-2.5">
                <SetupThisPc lead="This PC opened Orbit by its IP address, so the remote tab may say “mesh.orbit could not be found”. Set up this PC once:" />
              </div>
            ) : (
              <>
                <p className="text-xs text-subtle">{CERTIFICATE_HINT}</p>
                <SetupThisPc lead="The remote tab says “mesh.orbit could not be found” or warns about the certificate? This PC isn't set up for Orbit yet." />
              </>
            )}
          </div>
        </P.Content>
      </P.Portal>
      {shadow ? <ShadowDialog deviceId={d.id} hostname={d.hostname} initial={shadow} onClose={() => setShadow(null)} /> : null}
    </P.Root>
  )
}
