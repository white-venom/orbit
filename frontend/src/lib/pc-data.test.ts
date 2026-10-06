import { describe, expect, it } from 'vitest'
import {
  NEEDS_AGENT_024,
  activityDayLabel,
  activitySummary,
  agentAtLeast,
  bitlockerView,
  eventDetailRows,
  filterCount,
  firewallProfileStatus,
  hasPcDataTabs,
  linkText,
  makerAndModel,
  monitorText,
  monitorsCountText,
  namesText,
  pcDataMissing,
  printerFlags,
  screenLockView,
  screensText,
  topApps,
  wifiSignalStatus,
  type ActivityDay,
  type DeviceEventItem,
} from './pc-data'
import type { DeviceDetail } from './types'

const device = (over: Partial<DeviceDetail> = {}): DeviceDetail =>
  ({
    id: 1,
    hostname: 'HO-R1-PC05',
    type: 'pc',
    state: 'approved',
    online: 'online',
    discovered_by: 'agent',
    agent_version: '0.2.3',
    hardware: { manufacturer: null, model: null, cpu: null, cpu_cores: null, ram_gb: null, disks: [], bios_serial: null },
    security: { antivirus: null, windows_update: null },
    ...over,
  }) as DeviceDetail

const day = (d: string, users: ActivityDay['users'], active = 0, idle = 0): ActivityDay => ({
  day: d,
  totals: { users: users.length || (active ? 1 : 0), first_active_at: null, last_active_at: null, active_seconds: active, idle_seconds: idle },
  users,
})

describe('agent version and "not reported" reasons', () => {
  it('compares versions by number', () => {
    expect(agentAtLeast('0.2.4')).toBe(true)
    expect(agentAtLeast('0.10.0')).toBe(true)
    expect(agentAtLeast('0.2.3')).toBe(false)
    expect(agentAtLeast(null)).toBe(false)
    expect(agentAtLeast('dev')).toBe(false)
  })

  it('says an older agent needs 0.2.4, a new one "not reported yet", offline stays offline', () => {
    expect(pcDataMissing(device())).toBe(NEEDS_AGENT_024)
    expect(pcDataMissing(device({ agent_version: '0.2.4' }))).toBe('Not reported yet')
    // Sending any 0.2.4 field shows the agent is new enough, whatever version string it has.
    expect(pcDataMissing(device({ security: { antivirus: null, windows_update: null, firewall: { domain: true, private: true, public: true } } }))).toBe(
      'Not reported yet',
    )
    expect(pcDataMissing(device({ online: 'offline' }))).toMatch(/offline/)
  })

  it('shows the Activity and Events tabs only for devices with the Windows agent', () => {
    expect(hasPcDataTabs(device())).toBe(true)
    expect(hasPcDataTabs(device({ type: 'rdp_server' }))).toBe(true)
    expect(hasPcDataTabs(device({ type: 'switch' }))).toBe(false)
    expect(hasPcDataTabs(device({ type: 'rdp_client', discovered_by: 'rdp' }))).toBe(false)
  })
})

describe('hardware text', () => {
  it('names a monitor once with its year and serial', () => {
    expect(monitorText({ manufacturer: 'Dell', model: 'DELL P2419H', serial: 'CN0AB', year: 2021 })).toBe('Dell P2419H · 2021 · serial CN0AB')
    expect(monitorText({ manufacturer: 'LG', model: '22MK400', serial: null, year: null })).toBe('LG 22MK400')
    expect(monitorText({ manufacturer: null, model: null, serial: null, year: null })).toBe('Monitor')
  })

  it('words the monitor count and a session\'s screens', () => {
    expect(monitorsCountText(3)).toBe('3 monitors')
    expect(monitorsCountText(1)).toBe('1 monitor')
    expect(monitorsCountText(0)).toBe('')
    expect(monitorsCountText(null)).toBe('')
    expect(screensText([{ w: 1920, h: 1080 }, { w: 1920, h: 1080 }])).toBe('2 screens: 1920×1080, 1920×1080')
    expect(screensText([{ w: 2560, h: 1440 }])).toBe('1 screen: 2560×1440')
    expect(screensText(null)).toBe('')
    expect(screensText([])).toBe('')
  })

  it('names the maker once in "make and model" (QA B6: "HP HP ProDesk")', () => {
    expect(makerAndModel('HP', 'HP ProDesk 600 G3 SFF')).toBe('HP ProDesk 600 G3 SFF')
    expect(makerAndModel('Dell', 'DELL OptiPlex 7090')).toBe('Dell OptiPlex 7090')
    expect(makerAndModel('VirtualBox', 'VirtualBox')).toBe('VirtualBox')
    expect(makerAndModel('HP', 'HPE ProLiant')).toBe('HP HPE ProLiant') // not the same word
    expect(makerAndModel('Lenovo', 'ThinkCentre M70q')).toBe('Lenovo ThinkCentre M70q')
    expect(makerAndModel(null, 'Model X')).toBe('Model X')
    expect(makerAndModel('  ', null)).toBe('')
  })

  it('lists keyboards and mice', () => {
    expect(namesText([{ name: 'HID Keyboard Device' }], 'keyboards')).toBe('HID Keyboard Device')
    expect(namesText([{ name: 'A' }, { name: 'B' }], 'mice')).toBe('2 mice: A, B')
  })

  it('flags printers', () => {
    expect(printerFlags({ name: 'P', driver: null, port: 'IP_1.2.3.4', network: true, default: true, shared: false })).toEqual(['Default', 'Network'])
    expect(printerFlags({ name: 'P', driver: null, port: 'USB001', network: false, default: false, shared: true })).toEqual(['USB', 'Shared'])
  })

  it('describes cable and Wi-Fi', () => {
    const wifi = { ssid: 'Orbit-Office', signal_pct: 72, band: '5 GHz', rx_mbps: 433, tx_mbps: 390 }
    expect(linkText({ kind: 'wifi', wifi })).toBe('Connected by Wi-Fi (Orbit-Office, 72 %, 5 GHz)')
    expect(linkText({ kind: 'ethernet', wifi: null })).toBe('Cable')
    expect(linkText({ kind: 'both', wifi: null })).toBe('Cable and Wi-Fi')
    expect(linkText({ kind: 'none', wifi: null })).toBe('No network card up')
    expect(wifiSignalStatus({ kind: 'wifi', wifi: { ...wifi, signal_pct: 30 } })?.kind).toBe('warn')
    expect(wifiSignalStatus({ kind: 'wifi', wifi })).toBeNull()
  })
})

describe('security views', () => {
  it('shows disk encryption', () => {
    expect(bitlockerView({ volumes: [{ drive: 'C:', protection: 'on', status: 'Fully encrypted', method: 'XTS-AES 128' }], system_drive: 'on' })).toEqual({
      status: { kind: 'ok', label: 'On' },
      note: 'Fully encrypted · XTS-AES 128',
    })
    expect(bitlockerView({ volumes: [], system_drive: 'off', reason: 'not_installed' }).note).toMatch(/not installed/)
    expect(bitlockerView({ volumes: [], system_drive: 'unknown', reason: 'access_denied' }).status.kind).toBe('unknown')
  })

  it('shows the screen lock and warns above 15 minutes', () => {
    expect(screenLockView({ enabled: true, timeout_seconds: 600, source: 'policy' }).status).toEqual({ kind: 'ok', label: 'On, after 10 min' })
    expect(screenLockView({ enabled: true, timeout_seconds: 1800, source: 'user' }).status).toEqual({ kind: 'warn', label: 'After 30 min' })
    expect(screenLockView({ enabled: false, timeout_seconds: null, source: 'none' }).status.label).toBe('Off')
    expect(screenLockView({ enabled: false, timeout_seconds: null, source: 'user', users_checked: 3, users_without_lock: 1 }).note).toBe(
      '1 of 3 signed-in users have no screen lock',
    )
    expect(screenLockView({ enabled: null, timeout_seconds: null, source: 'unknown' }).status.kind).toBe('unknown')
  })

  it('marks a firewall profile that is off, critical when it is the one in use', () => {
    const fw = { domain: true, private: false, public: false, active: ['public' as const] }
    expect(firewallProfileStatus(fw, 'domain')).toEqual({ kind: 'ok', label: 'Domain: on' })
    expect(firewallProfileStatus(fw, 'private').kind).toBe('warn')
    expect(firewallProfileStatus(fw, 'public').kind).toBe('crit')
    expect(firewallProfileStatus({ domain: null, private: null, public: null }, 'public').label).toBe('Public: unknown')
  })
})

describe('activity', () => {
  it('labels days', () => {
    expect(activityDayLabel('2026-09-30', '2026-09-30')).toBe('Today')
    expect(activityDayLabel('2026-09-29', '2026-09-30')).toBe('Yesterday')
    expect(activityDayLabel('2026-09-28', '2026-09-30')).toBe('Mon 28 Sep')
  })

  it('adds up a range and finds the most used apps', () => {
    const u = (name: string, apps: [string, number][]) => ({
      username: name,
      first_active_at: null,
      last_active_at: null,
      active_seconds: 100,
      idle_seconds: 10,
      apps: apps.map(([app, seconds]) => ({ app, title: null, seconds })),
    })
    const days = [
      day('2026-09-30', [u('a', [['excel', 50], ['chrome', 30]])], 100, 10),
      day('2026-09-29', [], 0, 0),
      day('2026-09-28', [u('a', [['chrome', 40]]), u('b', [['tally', 5]])], 200, 20),
    ]
    expect(activitySummary(days)).toEqual({ daysActive: 2, active: 300, idle: 30 })
    expect(topApps(days, 2).map((a) => [a.app, a.seconds])).toEqual([
      ['chrome', 70],
      ['excel', 50],
    ])
  })

  it('counts only days with at least a minute of activity (QA B13: "0m" days counted)', () => {
    const idleUser = { username: 'a', first_active_at: null, last_active_at: null, active_seconds: 0, idle_seconds: 600, apps: [] }
    const days = [
      day('2026-10-03', [idleUser], 0, 600), // signed in, never active: shows "0m"
      day('2026-10-02', [idleUser], 20, 300), // 20 seconds also shows "0m"
      day('2026-10-01', [idleUser], 90, 0),
    ]
    expect(activitySummary(days).daysActive).toBe(1)
  })
})

describe('events', () => {
  it('counts a filter from the unfiltered counts', () => {
    const counts = { usb_connected: 2, bsod: 1, app_crash: 4 }
    expect(filterCount(counts, [])).toBe(7)
    expect(filterCount(counts, ['bsod', 'app_crash', 'app_hang'])).toBe(5)
  })

  it('turns event details into plain labelled lines', () => {
    const usb: DeviceEventItem = {
      id: 1,
      at: '2026-09-30T05:00:00Z',
      kind: 'usb_connected',
      title: 'USB drive connected: HP USB Flash Drive (62.5 GB)',
      detail: { vendor: 'HP', model: 'USB Flash Drive', serial: '2512', size_gb: 62.5, source: 'partition_log' },
    }
    expect(eventDetailRows(usb)).toEqual([
      ['Maker', 'HP'],
      ['Model', 'USB Flash Drive'],
      ['Serial number', '2512'],
      ['Size', '62.5 GB'],
    ])
    // The name is in the title already.
    const admin: DeviceEventItem = { ...usb, kind: 'admin_added', detail: { name: 'PC\\rahul', kind: 'user', source: 'local' } }
    expect(eventDetailRows(admin)).toEqual([
      ['Account type', 'User'],
      ['Account', 'This PC'],
    ])
    const bsod: DeviceEventItem = { ...usb, kind: 'bsod', detail: { code: '0x0000001A', name: 'MEMORY_MANAGEMENT', dump_file: 'C:\\Windows\\MEMORY.DMP' } }
    expect(eventDetailRows(bsod)).toEqual([['Crash dump', 'C:\\Windows\\MEMORY.DMP']])
  })
})
