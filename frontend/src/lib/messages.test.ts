import { describe, expect, it } from 'vitest'
import { durationText, messageError, normalizeMessage, senderLine, targetText } from './messages'

describe('message text', () => {
  it('shows what msg.exe can show: one line, no double quotes', () => {
    expect(normalizeMessage('Lunch at 1 pm.\r\nSay "hi"\tto IT')).toBe("Lunch at 1 pm. Say 'hi' to IT")
    expect(normalizeMessage('  a \u0007 b  ')).toBe('a b')
    expect(normalizeMessage('Save to D:\\')).toBe('Save to D:')
    expect(normalizeMessage('one\u2028two')).toBe('one two')
  })
  it('checks the text and the minutes', () => {
    expect(messageError('  \n ', 5)).toBe('Write a message')
    expect(messageError('x'.repeat(501), 5)).toBe('At most 500 characters (now 501)')
    expect(messageError('x'.repeat(500), 5)).toBeNull()
    expect(messageError('hello', 0)).toBe('Show it for 1 to 60 minutes')
    expect(messageError('hello', 61)).toBe('Show it for 1 to 60 minutes')
  })
  it('says who gets it and for how long', () => {
    expect(targetText('devices', 0)).toBe('No PCs picked')
    expect(targetText('devices', 1)).toBe('1 PC')
    expect(targetText('rooms', 3)).toBe('3 rooms')
    expect(targetText('branches', 1)).toBe('1 branch')
    expect(durationText(1)).toBe('Shown for 1 minute, or until the user clicks OK.')
    expect(durationText(5)).toBe('Shown for 5 minutes, or until the user clicks OK.')
  })

  it('names the sender first, like the backend', () => {
    expect(senderLine({ full_name: 'Ravi "R"\nVerma', username: 'ravi' })).toBe("Orbit message from Ravi 'R' Verma:")
    expect(senderLine({ full_name: '', username: 'neha' })).toBe('Orbit message from neha:')
    expect(senderLine(null)).toBe('Orbit message from IT:')
  })
})