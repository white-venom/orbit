// The sign-in page's options (GET /api/auth/options, no session needed) and Settings → Sign-in (super admins):
// "Remember me on this computer". API calls and the small rules the sign-in page and the card use.
import { apiGet, apiPatch } from './api'

export interface SignInOptions {
  /** Show "Remember me on this computer" (a super admin can turn it off, e.g. when Orbit is opened on shared PCs). */
  allow_remember: boolean
  /** How long a remembered sign-in lasts (ORBIT_REMEMBER_DAYS, 1–30). */
  remember_days: number
  /** How long any other sign-in lasts at most (ORBIT_SESSION_HOURS); it also ends when the browser closes. */
  session_hours: number
}

export const signInApi = {
  options: () => apiGet<SignInOptions>('/auth/options'),
  /** Super admins. Needs "Confirm it's you" (asked by lib/api.ts). Off also ends the sign-ins already remembered. */
  update: (b: { allow_remember: boolean }) => apiPatch<SignInOptions>('/auth/options', b),
}

export const REMEMBER_LABEL = 'Remember me on this computer'

export interface LoginForm {
  username: string
  password: string
  totp: string
  needTotp: boolean
  remember: boolean
}

/**
 * The body of POST /auth/login. `remember` goes with both steps (the password, then the 2FA code), so it survives the
 * second step; it is only true while the box is offered.
 */
export function loginBody(f: LoginForm, allowRemember: boolean) {
  return {
    username: f.username.trim(),
    password: f.password,
    totp_code: f.needTotp ? f.totp.trim() : undefined,
    remember: allowRemember && f.remember,
  }
}

function days(n: number): string {
  return Number.isInteger(n) && n > 0 ? `${n} ${n === 1 ? 'day' : 'days'}` : 'a few days'
}

function hours(n: number): string {
  return Number.isInteger(n) && n > 0 ? `${n} ${n === 1 ? 'hour' : 'hours'}` : 'a few hours'
}

/** The hint under the box on the sign-in page. */
export function rememberHint(rememberDays: number): string {
  return `Stay signed in for ${days(rememberDays)}. Don't tick this on a shared PC.`
}

/** What the box does, for Settings → Sign-in. */
export function rememberSummary(o: Pick<SignInOptions, 'remember_days' | 'session_hours'>): string {
  return (
    `Ticked, the browser stays signed in for ${days(o.remember_days)}. Not ticked, the sign-in ends when the browser ` +
    `closes, and after ${hours(o.session_hours)} at most.`
  )
}
