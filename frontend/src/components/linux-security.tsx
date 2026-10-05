// Linux rows for the device page's "Software & security" card (the Linux agent, lib/linux.ts): package updates,
// firewall, LUKS disk encryption, sudo / wheel members, and the agent-update note. They replace the Windows rows
// (antivirus, Windows Update, BitLocker, screen lock, Windows Firewall), which never apply to Linux.
// Plain functions that return rows for <KeyValue> (not components), like components/pc-hardware.tsx.
import type { ReactNode } from 'react'
import type { DeviceDetail } from '@/lib/types'
import { LINUX_AGENT_UPDATE_HINT, linuxFirewallView, linuxUpdatesView, luksView } from '@/lib/linux'
import { missingReason } from '@/lib/status'
import { StatusBadge } from '@/components/ui/status'
import { OverflowList } from '@/components/overflow-list'

type Row = [string, ReactNode, boolean?]

const note = (content: ReactNode) => <span className="text-xs text-subtle">{content}</span>
const missing = (text: string) => <span className="text-subtle">{text}</span>

function badgeWithNote(key: string, status: Parameters<typeof StatusBadge>[0]['status'], text: string | null) {
  return (
    <span key={key} className="flex flex-col gap-0.5">
      <span>
        {/* Long labels ("3 security updates pending") wrap on a phone instead of sticking out. */}
        <StatusBadge status={status} className="h-auto min-h-5 whitespace-normal py-0.5" />
      </span>
      {text ? note(text) : null}
    </span>
  )
}

export function linuxSecurityRows(d: DeviceDetail): Row[] {
  const sec = d.security
  const why = missingReason(d)
  const rows: Row[] = []
  if (d.os.kernel) rows.push(['Kernel', d.os.kernel, true])
  if (d.os.desktop) rows.push(['Desktop', d.os.desktop])

  if (sec.linux_updates) {
    const v = linuxUpdatesView(sec.linux_updates)
    rows.push(['Updates', badgeWithNote('upd', v.status, v.note)])
  } else rows.push(['Updates', missing(why)])

  rows.push(['Firewall', sec.linux_firewall ? <StatusBadge key="fw" status={linuxFirewallView(sec.linux_firewall)} /> : missing(why)])

  if (sec.luks) {
    const v = luksView(sec.luks)
    rows.push(['Disk encryption', badgeWithNote('luks', v.status, v.note)])
  } else rows.push(['Disk encryption', missing(why)])

  const admins = sec.local_admins
  if (admins) {
    rows.push([
      `sudo / wheel members (${admins.length})`,
      admins.length === 0 ? (
        missing('None')
      ) : (
        <OverflowList
          key="sudo"
          items={admins.map((a) => ({ key: a.name, label: a.name }))}
          shown={4}
          noun={['account', 'accounts']}
          mono
        />
      ),
    ])
  } else rows.push(['sudo / wheel members', missing(sec.linux_updates || sec.luks ? 'Could not be read on this device' : why)])
  rows.push(['Agent updates', note(LINUX_AGENT_UPDATE_HINT)])
  return rows
}

/** Hardware rows the Linux agent may send (network link, monitors, printers): only those it sent. */
export function linuxHardwareRows(d: DeviceDetail): Row[] {
  const hw = d.hardware
  const rows: Row[] = []
  if (hw.monitors && hw.monitors.length > 0)
    rows.push([`Monitors (${hw.monitors.length})`, hw.monitors.map((m) => [m.manufacturer, m.model].filter(Boolean).join(' ')).join(', ')])
  if (hw.printers && hw.printers.length > 0) rows.push([`Printers (${hw.printers.length})`, hw.printers.map((p) => p.name).join(', ')])
  return rows
}
