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
  /** A remembered sign-in also ends after this many days without use (1–30; super admins change it). */
  remember_idle_days?: number
  /** How long one "Confirm it's you" lasts, in minutes (STEP_UP_CHOICES; super admins change it). */
  step_up_minutes?: number
}

export const signInApi = {
  options: () => apiGet<SignInOptions>('/auth/options'),
  /** Super admins. Needs "Confirm it's you" (asked by lib/api.ts). Off also ends the sign-ins already remembered. */
  update: (b: { allow_remember?: boolean; remember_idle_days?: number; step_up_minutes?: number }) => apiPatch<SignInOptions>('/auth/options', b),
}

/** The idle limit that actually applies (none when it is not shorter than the remembered sign-in itself). */
function idleLimit(rememberDays: number, idleDays: number | undefined): number | null {
  return idleDays !== undefined && Number.isInteger(idleDays) && idleDays > 0 && idleDays < rememberDays ? idleDays : null
}

export const REMEMBER_LABEL = 'Remember me on this computer'

/** The minutes "Confirm it's you" can last (the server accepts only these; 30 is the default). */
export const STEP_UP_CHOICES = [5, 15, 30, 60] as const
export const STEP_UP_DEFAULT_MINUTES = 30

/** A saved value as one of the choices (anything else counts as the default, like the server does). */
export function stepUpChoice(n: number | undefined): number {
  return STEP_UP_CHOICES.some((c) => c === n) ? (n as number) : STEP_UP_DEFAULT_MINUTES
}

export function stepUpLabel(minutes: number): string {
  return `${minutes} minutes`
}

/** The small line in the "Confirm it's you" dialog. */
export function stepUpNote(minutes: number | undefined): string {
  return `You won't be asked again for ${stepUpChoice(minutes)} minutes.`
}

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
export function rememberHint(rememberDays: number, idleDays?: number): string {
  const idle = idleLimit(rememberDays, idleDays)
  const unused = idle === null ? '' : ` (or until it is not used for ${days(idle)})`
  return `Stay signed in for ${days(rememberDays)}${unused}. Don't tick this on a shared PC.`
}

/** What the box does, for Settings → Sign-in. */
export function rememberSummary(o: Pick<SignInOptions, 'remember_days' | 'session_hours' | 'remember_idle_days'>): string {
  const idle = idleLimit(o.remember_days, o.remember_idle_days)
  const unused = idle === null ? '' : `, or until it is not used for ${days(idle)}`
  return (
    `Ticked, the browser stays signed in for ${days(o.remember_days)}${unused}. Not ticked, the sign-in ends when the ` +
    `browser closes, and after ${hours(o.session_hours)} at most.`
  )
}
