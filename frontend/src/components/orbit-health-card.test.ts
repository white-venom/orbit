// Request 117: the "Online, monitoring agent missing" status and the rows of the Overview's "Orbit health" card.
import { describe, expect, it } from 'vitest'
import { deviceStatus, monitoringMissingStatus } from '@/lib/status'
import { HEALTH_LINK, healthRows, type HealthRule } from '@/lib/alerts'

const rule = (id: string, count = 0, enabled = true): HealthRule => ({
  rule: id,
  label: id,
  count,
  severity: count > 0 ? 'warning' : null,
  enabled,
})

describe('deviceStatus', () => {
  it('shows a PC seen only by MeshCentral as online, monitoring agent missing (never offline)', () => {
    expect(deviceStatus({ online: 'online', monitoring_missing: true })).toEqual(monitoringMissingStatus)
    expect(monitoringMissingStatus.label).toBe('Online, monitoring agent missing')
  })
  it('keeps the plain states otherwise', () => {
    expect(deviceStatus({ online: 'online' }).label).toBe('Online')
    expect(deviceStatus({ online: 'offline', monitoring_missing: false }).label).toBe('Offline')
    expect(deviceStatus({ online: 'online', monitoring_missing: true, state: 'retired' }).label).toBe('Retired')
  })
})

describe('healthRows', () => {
  it('always lists the four main questions, in order, and others only when they have alerts', () => {
    const rows = healthRows([
      rule('agent.update_paused'),
      rule('agent.service_stopped', 2),
      rule('health.update_failed', 1),
      rule('health.updater_silent'),
      rule('pc.remote_link'),
      rule('health.monitoring_missing'),
    ])
    expect(rows.map((r) => r.rule)).toEqual([
      'health.monitoring_missing',
      'pc.remote_link',
      'health.updater_silent',
      'health.update_failed',
      'agent.service_stopped',
    ])
  })
  it('leaves out a main rule that is switched off', () => {
    expect(healthRows([rule('pc.remote_link', 0, false), rule('health.update_failed')]).map((r) => r.rule)).toEqual([
      'health.update_failed',
    ])
  })
  it('links to the Alerts tab on the Orbit health group', () => {
    expect(HEALTH_LINK).toBe('/alerts?group=Orbit%20health')
  })
})
