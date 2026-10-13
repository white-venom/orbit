// Remote → Screen on RDP servers and shared PCs (queue item T4): pick the console or one signed-in user's session for
// the desktop (the link asks MeshCentral for that Windows session), and "Shadow this session", the Windows way in
// (mstsc /shadow) for when MeshCentral can't show it. Used by components/remote-button.tsx.
import { useState } from 'react'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { useMutation } from '@tanstack/react-query'
import { Check, Copy } from 'lucide-react'
import { copyText } from '@/lib/install-agent'
import { remoteApi, type ScreenChoice, type ShadowInfo } from '@/lib/remote'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Checkbox } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

/** The Screen list at the top of the Remote menu. Picking an entry keeps the menu open; Desktop below then asks for it. */
export function ScreenPicker({
  choices,
  value,
  onChange,
}: {
  choices: ScreenChoice[]
  value: string
  onChange: (key: string) => void
}) {
  return (
    <>
      <Dropdown.Label className="px-2 pb-0.5 pt-1.5 text-xs font-medium text-muted">Screen</Dropdown.Label>
      <Dropdown.RadioGroup value={value} onValueChange={onChange} aria-label="Screen">
        {choices.map((c) => (
          <Dropdown.RadioItem
            key={c.key}
            value={c.key}
            disabled={!!c.disabled}
            // Keep the menu open: the Desktop and Shadow entries below use the choice.
            onSelect={(e) => e.preventDefault()}
            className="flex cursor-pointer select-none items-start gap-2 rounded-sm px-2 py-1.5 text-sm text-text outline-none data-[disabled]:cursor-not-allowed data-[highlighted]:bg-surface-2 data-[disabled]:text-muted"
          >
            <span className="mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border border-border-strong" aria-hidden>
              <Dropdown.ItemIndicator>
                <span className="block size-2 rounded-full bg-primary" />
              </Dropdown.ItemIndicator>
            </span>
            <span className="flex min-w-0 flex-col">
              <span className="truncate">{c.label}</span>
              <span className="text-xs text-subtle [overflow-wrap:anywhere]">{c.disabled ?? c.detail}</span>
            </span>
          </Dropdown.RadioItem>
        ))}
      </Dropdown.RadioGroup>
      <p className="px-2 pb-1 pt-0.5 text-xs text-subtle">
        Desktop asks for the chosen screen; Terminal and Files work on the whole machine. MeshCentral shows one desktop per
        machine at a time.
      </p>
    </>
  )
}

/** "Shadow this session": the mstsc command the server built (each change asks it again, audited), with what Windows
 *  needs for it. Options the user may not use are not offered. */
export function ShadowDialog({
  deviceId,
  hostname,
  initial,
  onClose,
}: {
  deviceId: number
  hostname: string
  initial: ShadowInfo
  onClose: () => void
}) {
  const toast = useToast()
  const [info, setInfo] = useState(initial)
  const [copied, setCopied] = useState(false)
  const who = info.username
  const change = useMutation({
    mutationFn: (flags: { control: boolean; no_consent_prompt: boolean }) =>
      remoteApi.shadow(deviceId, { session_id: info.session_id, session_user: info.username, ...flags }),
    onSuccess: setInfo,
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not change the command'),
  })

  const copy = async () => {
    if (await copyText(info.command)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } else toast.error('Could not copy. Select the command and copy it by hand.')
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => (v ? undefined : onClose())}
      title={`Shadow ${who}'s session`}
      description={`The Windows way into one Remote Desktop session on ${hostname}, for when the desktop can't show it.`}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" icon={copied ? <Check /> : <Copy />} onClick={() => void copy()} disabled={change.isPending}>
            {copied ? 'Copied' : 'Copy command'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <p className="text-sm text-muted">Run it on a Windows PC in the office network (Start → Run, or a command prompt):</p>
          <code
            aria-label="Shadow command"
            aria-busy={change.isPending}
            className="block rounded-md border border-border bg-surface-2 px-3 py-2 font-mono text-sm text-text [overflow-wrap:anywhere]"
          >
            {info.command}
          </code>
        </div>
        <div className="flex flex-col gap-3">
          <Checkbox
            checked={info.control}
            onCheckedChange={(v) => change.mutate({ control: v, no_consent_prompt: info.no_consent_prompt })}
            disabled={!info.control_allowed || change.isPending}
            label="Control the session (/control)"
            description={info.control_allowed ? 'Without it you only watch.' : 'Your rights allow watching only.'}
          />
          {info.no_prompt_allowed ? (
            <Checkbox
              checked={info.no_consent_prompt}
              onCheckedChange={(v) => change.mutate({ control: info.control, no_consent_prompt: v })}
              disabled={change.isPending}
              label={`Don't ask ${who} first (/noConsentPrompt)`}
              description="Works only where the server's policy allows it (see below)."
            />
          ) : null}
        </div>
        <ul className="flex list-disc flex-col gap-1 pl-5 text-xs text-muted">
          <li>Your Windows account must be an administrator on {hostname}. Add /prompt to sign in as another account.</li>
          <li>
            Windows asks {who} to allow it, unless the server's Group Policy says otherwise: Computer Configuration → Administrative
            Templates → Windows Components → Remote Desktop Services → Remote Desktop Session Host → Connections → "Set rules for remote
            control of Remote Desktop Services user sessions".
          </li>
          <li>The server's firewall must let your PC in for "Remote Desktop - Shadow (TCP-In)" and file and printer sharing (SMB).</li>
          <li>A disconnected session can't be shadowed. Screenshot shows every session's screen without any of this.</li>
        </ul>
      </div>
    </Dialog>
  )
}
