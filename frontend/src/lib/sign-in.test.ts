import { describe, expect, it } from 'vitest'
import { loginBody, rememberHint, rememberSummary, type LoginForm } from './sign-in'

const form: LoginForm = { username: '  admin ', password: ' pass word ', totp: ' 123456 ', needTotp: false, remember: true }

describe('loginBody', () => {
  it('sends remember with the password step while the box is offered', () => {
    expect(loginBody(form, true)).toEqual({ username: 'admin', password: ' pass word ', totp_code: undefined, remember: true })
  })

  it('sends remember again with the 2FA step', () => {
    expect(loginBody({ ...form, needTotp: true }, true)).toEqual({
      username: 'admin',
      password: ' pass word ',
      totp_code: '123456',
      remember: true,
    })
  })

  it('never sends remember when the box is not offered or not ticked', () => {
    expect(loginBody(form, false).remember).toBe(false)
    expect(loginBody({ ...form, remember: false }, true).remember).toBe(false)
    expect(loginBody({ ...form, needTotp: true }, false).remember).toBe(false)
  })
})

describe('remember texts', () => {
  it('says how long and warns about shared PCs', () => {
    expect(rememberHint(7)).toBe("Stay signed in for 7 days. Don't tick this on a shared PC.")
    expect(rememberHint(1)).toBe("Stay signed in for 1 day. Don't tick this on a shared PC.")
    expect(rememberHint(0)).toBe("Stay signed in for a few days. Don't tick this on a shared PC.")
  })

  it('explains both kinds of sign-in for the Settings card', () => {
    expect(rememberSummary({ remember_days: 7, session_hours: 12 })).toBe(
      'Ticked, the browser stays signed in for 7 days. Not ticked, the sign-in ends when the browser closes, and after 12 hours at most.',
    )
    expect(rememberSummary({ remember_days: 30, session_hours: 1 })).toContain('30 days')
    expect(rememberSummary({ remember_days: 30, session_hours: 1 })).toContain('after 1 hour at most')
  })

  it('mentions the idle limit when it is shorter than the remembered sign-in', () => {
    expect(rememberHint(7, 3)).toBe("Stay signed in for 7 days (or until it is not used for 3 days). Don't tick this on a shared PC.")
    expect(rememberHint(7, 1)).toContain('not used for 1 day)')
    expect(rememberSummary({ remember_days: 7, session_hours: 12, remember_idle_days: 3 })).toBe(
      'Ticked, the browser stays signed in for 7 days, or until it is not used for 3 days. Not ticked, the sign-in ends ' +
        'when the browser closes, and after 12 hours at most.',
    )
    // Not shorter (or unknown): nothing to add.
    expect(rememberHint(3, 3)).toBe("Stay signed in for 3 days. Don't tick this on a shared PC.")
    expect(rememberHint(7, 0)).toBe("Stay signed in for 7 days. Don't tick this on a shared PC.")
    expect(rememberSummary({ remember_days: 2, session_hours: 12, remember_idle_days: 5 })).not.toContain('not used')
  })
})
