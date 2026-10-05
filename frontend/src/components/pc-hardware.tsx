// Agent 0.2.4 rows for the device page's Hardware and "Software & security" cards: cable or Wi-Fi, monitors, keyboards
// and mice, printers; disk encryption (BitLocker), local admin accounts, screen lock and Windows Firewall per profile.
// A row whose data has not arrived says why ("Not reported yet (needs agent 0.2.4)", "device is offline", ...).
// Plain functions that return rows for <KeyValue> (not components), so the cards keep one list of rows.
import { Fragment, type ReactNode } from 'react'
import type { DeviceDetail } from '@/lib/types'
import {
  ADMIN_SOURCE_LABEL,
  FIREWALL_PROFILES,
  bitlockerView,
  firewallProfileStatus,
  hasPcDataTabs,
  linkText,
  monitorText,
  namesText,
  pcDataMissing,
  printerFlags,
  screenLockView,
  wifiSignalStatus,
} from '@/lib/pc-data'
import { StatusBadge } from '@/components/ui/status'
import { OverflowList } from '@/components/overflow-list'

type Row = [string, ReactNode, boolean?]

const missing = (text: string, key?: string) => (
  <span key={key} className="text-subtle">
    {text}
  </span>
)

const note = (content: ReactNode) => <span className="text-xs text-subtle">{content}</span>

const list = (label: string, items: { key: string; node: ReactNode }[]) => (
  <ul className="flex flex-col gap-0.5" aria-label={label}>
    {items.map((it) => (
      <li key={it.key}>{it.node}</li>
    ))}
  </ul>
)

/** Rows for the Hardware card (none for devices without the Windows agent, e.g. switches). */
export function pcHardwareRows(d: DeviceDetail): Row[] {
  if (!hasPcDataTabs(d)) return []
  const hw = d.hardware
  const why = pcDataMissing(d)
  const rows: Row[] = []

  const link = hw.network_link
  if (link) {
    const weak = wifiSignalStatus(link)
    rows.push([
      'Connection',
      <span key="link" className="flex flex-wrap items-center gap-1.5">
        {linkText(link)}
        {weak ? <StatusBadge status={weak} /> : null}
      </span>,
    ])
  } else rows.push(['Connection', missing(why)])

  if (!hw.monitors) rows.push(['Monitors', missing(why)])
  else if (hw.monitors.length === 0) rows.push(['Monitors', missing('None connected')])
  else
    rows.push([
      hw.monitors.length === 1 ? 'Monitor' : `Monitors (${hw.monitors.length})`,
      list(
        'Monitors',
        hw.monitors.map((m, i) => ({ key: `${m.serial ?? ''}-${i}`, node: monitorText(m) })),
      ),
    ])

  const per = hw.peripherals
  if (!per) rows.push(['Keyboard and mouse', missing(why)])
  else {
    rows.push(['Keyboard', per.keyboards.length ? namesText(per.keyboards, 'keyboards') : missing('None found')])
    rows.push(['Mouse', per.mice.length ? namesText(per.mice, 'mice') : missing('None found')])
  }

  if (!hw.printers) rows.push(['Printers', missing(why)])
  else if (hw.printers.length === 0) rows.push(['Printers', missing('None installed')])
  else
    rows.push([
      hw.printers.length === 1 ? 'Printer' : `Printers (${hw.printers.length})`,
      list(
        'Printers',
        hw.printers.map((p) => ({
          key: p.name,
          node: (
            <span className="flex flex-col">
              <span className="break-words">{p.name}</span>
              {note(`${printerFlags(p).join(' · ')}${p.port ? ` · ${p.port}` : ''}`)}
            </span>
          ),
        })),
      ),
    ])
  return rows
}

/** Rows for the "Software & security" card (none for devices without the Windows agent). */
export function pcSecurityRows(d: DeviceDetail): Row[] {
  if (!hasPcDataTabs(d)) return []
  const sec = d.security
  const why = pcDataMissing(d)
  const rows: Row[] = []

  if (sec.bitlocker) {
    const v = bitlockerView(sec.bitlocker)
    rows.push([
      'Disk encryption',
      <span key="bl" className="flex flex-col gap-0.5">
        <span className="flex flex-wrap items-center gap-1.5">
          <StatusBadge status={v.status} />
          <span className="text-xs text-muted">BitLocker, system drive</span>
        </span>
        {v.note ? note(v.note) : null}
      </span>,
    ])
  } else rows.push(['Disk encryption', missing(why)])

  const admins = sec.local_admins
  if (admins) {
    const detail = (a: (typeof admins)[number]) => `${ADMIN_SOURCE_LABEL[a.source]}${a.kind === 'group' ? ' · group' : ''}`
    rows.push([
      `Local admins (${admins.length})`,
      admins.length > 5 ? (
        <OverflowList
          key="la"
          items={admins.map((a) => ({ key: a.name, label: a.name, detail: detail(a) }))}
          shown={3}
          noun={['admin account', 'admin accounts']}
          mono
        />
      ) : (
        list(
          'Local admin accounts',
          admins.map((a) => ({
            key: a.name,
            node: (
              <span className="flex flex-wrap items-baseline gap-x-1.5">
                {/* "WIN-OBU4J742GQC\Administrator" breaks after the backslash, never inside a word (it broke as
                    "…\Admini / strator"); a single over-long word still wraps rather than widen the card. */}
                <span className="break-words font-mono text-[12.5px]">
                  {a.name.split('\\').map((part, i) => (
                    <Fragment key={i}>
                      {i > 0 ? (
                        <>
                          {'\\'}
                          <wbr />
                        </>
                      ) : null}
                      {part}
                    </Fragment>
                  ))}
                </span>
                {note(detail(a))}
              </span>
            ),
          })),
        )
      ),
    ])
  } else {
    // The agent is 0.2.4 (it sent the other parts) but could not read the Administrators group.
    const unreadable = why === 'Not reported yet' && (sec.bitlocker || sec.firewall)
    rows.push(['Local admins', missing(unreadable ? 'Could not be read on this PC' : why)])
  }

  if (sec.screen_lock) {
    const v = screenLockView(sec.screen_lock)
    rows.push([
      'Screen lock',
      <span key="sl" className="flex flex-col gap-0.5">
        <span>
          <StatusBadge status={v.status} />
        </span>
        {v.note ? note(v.note) : null}
      </span>,
    ])
  } else rows.push(['Screen lock', missing(why)])

  if (sec.firewall) {
    const fw = sec.firewall
    rows.push([
      'Windows Firewall',
      <span key="fw" className="flex flex-col gap-0.5">
        <span className="flex flex-wrap items-center gap-1.5">
          {FIREWALL_PROFILES.map((p) => (
            <StatusBadge key={p.key} status={firewallProfileStatus(fw, p.key)} />
          ))}
        </span>
        {fw.active && fw.active.length > 0
          ? note(`In use now: ${fw.active.map((k) => FIREWALL_PROFILES.find((p) => p.key === k)?.label ?? k).join(', ')}`)
          : null}
      </span>,
    ])
  } else rows.push(['Windows Firewall', missing(why)])
  return rows
}
