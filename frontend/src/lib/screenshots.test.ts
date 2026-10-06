import { describe, expect, it } from 'vitest'
import type { DeviceDetail } from './types'
import { failureText, jobFinished, progressText, showsScreenshotButton, skipLine, skipText, type ScreenshotJob } from './screenshots'

const dev = (over: Partial<DeviceDetail>): DeviceDetail =>
  ({ id: 1, hostname: 'BR1-R1-PC01', type: 'pc', discovered_by: 'agent', ...over }) as DeviceDetail

const job = (over: Partial<ScreenshotJob>): ScreenshotJob =>
  ({ id: 5, status: 'running', target_status: 'running', reason: null, taken: 0, ...over })

describe('screenshot helpers', () => {
  it('shows the button only for agent PCs and servers', () => {
    expect(showsScreenshotButton(dev({}))).toBe(true)
    expect(showsScreenshotButton(dev({ type: 'shared_pc' }))).toBe(true)
    expect(showsScreenshotButton(dev({ type: 'rdp_server' }))).toBe(true)
    // A branch PC typed "RDP-connected PC" with the agent (live QA: the button was missing).
    expect(showsScreenshotButton(dev({ type: 'rdp_client' }))).toBe(true)
    // An agentless (RDP-only) PC or a switch cannot be captured.
    expect(showsScreenshotButton(dev({ type: 'rdp_client', discovered_by: 'rdp' }))).toBe(false)
    expect(showsScreenshotButton(dev({ type: 'switch' }))).toBe(false)
    expect(showsScreenshotButton(dev({ type: 'pc', discovered_by: 'scan' }))).toBe(false)
  })

  it('knows when a take is over', () => {
    expect(jobFinished(null)).toBe(false)
    expect(jobFinished(job({ status: 'running', target_status: 'running' }))).toBe(false)
    expect(jobFinished(job({ status: 'running', target_status: 'ok' }))).toBe(true)
    expect(jobFinished(job({ status: 'done', target_status: 'ok' }))).toBe(true)
    expect(jobFinished(job({ status: 'cancelled', target_status: 'cancelled' }))).toBe(true)
    expect(jobFinished(job({ status: 'running', target_status: 'waiting' }))).toBe(false)
  })

  it('describes progress', () => {
    expect(progressText(job({ target_status: 'waiting' }))).toMatch(/come online/i)
    expect(progressText(job({ taken: 2 }))).toContain('2 pictures')
    expect(progressText(job({ taken: 0 }))).toMatch(/taking the picture/i)
  })

  it('explains a take that produced no pictures', () => {
    expect(failureText(job({ status: 'done', target_status: 'ok' }), 1)).toBe(false)
    expect(failureText(job({ status: 'done', target_status: 'ok' }), 0)).toMatch(/no one is signed in/i)
    // The PC's own reason wins over the general text, in plain words, each reason once.
    const locked = 'session 1: could not capture the screen (lock screen or secure desktop)'
    expect(failureText(job({ status: 'done', target_status: 'ok', skipped: [locked, locked.replace('1', '2')] }), 0)).toBe(
      'The screen is locked, or a Windows security prompt is open. Windows allows no picture of it: try again while someone is working on the PC.',
    )
    expect(failureText(job({ status: 'done', target_status: 'ok', skipped: ['session 3: disconnected, no picture'] }), 0)).toMatch(
      /disconnected/,
    )
    expect(failureText(job({ status: 'done', target_status: 'ok', skipped: ['session 1: the picture could not be saved'] }), 0)).toMatch(
      /could not save the picture/,
    )
    expect(failureText(job({ status: 'done', target_status: 'ok', skipped: ['session 1: the capture took longer than 30 seconds'] }), 0)).toMatch(
      /too long/,
    )
    expect(failureText(job({ status: 'running', target_status: 'failed', reason: 'PC offline' }), 0)).toBe('PC offline')
    expect(failureText(job({ status: 'done', target_status: 'ok', skipped: ['nobody is signed in'] }), 0)).toBe(
      'No one is signed in on this PC right now, so there is no screen to capture.',
    )
  })

  it('writes one plain line per skipped session', () => {
    expect(skipText('nobody is signed in')).toMatch(/^No one is signed in/)
    expect(skipLine('session 3 (anil): disconnected, no picture')).toBe('Session 3 (anil): disconnected')
    expect(skipLine('session 2: the picture could not be saved')).toMatch(/^Session 2: The PC could not save/)
    expect(skipLine('nobody is signed in')).toMatch(/^No one is signed in/)
  })
})
