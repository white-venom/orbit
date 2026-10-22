import { expect, type Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import { mkdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const ADMIN = { username: 'admin', password: 'orbit-admin-123' }
export const SCREENSHOT_DIR = join(dirname(fileURLToPath(import.meta.url)), 'screenshots')

export type Theme = 'light' | 'dark'

/** Logs in through the API (the cookie lands in the page's browser context). */
export async function apiLogin(page: Page, username = ADMIN.username, password = ADMIN.password) {
  const res = await page.request.post('/api/auth/login', { data: { username, password } })
  expect(res.status(), `login as ${username}`).toBe(200)
}

/** Logs in through the sign-in form. */
export async function uiLogin(page: Page, username = ADMIN.username, password = ADMIN.password) {
  await page.getByLabel('Username').fill(username)
  // exact: the eye button inside the field is labelled "Show password".
  await page.getByLabel('Password', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

export async function logoutViaMenu(page: Page) {
  await page.getByRole('button', { name: /^Account menu for/ }).click()
  await page.getByRole('menuitem', { name: 'Log out' }).click()
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
}

/** Sets the saved theme and reloads so the pre-paint script in index.html applies it. */
export async function setTheme(page: Page, theme: Theme) {
  await page.evaluate((t) => localStorage.setItem('orbit-theme', t), theme)
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
}

/** An expected 4xx: method + path regex + status. */
export interface AllowedFailure {
  path: RegExp
  status: number
}

// The app asks /auth/me on start; a logged-out visitor gets 401 by design.
const ALWAYS_ALLOWED: AllowedFailure[] = [{ path: /\/api\/auth\/me$/, status: 401 }]

/**
 * Records console errors, page errors, failed requests and HTTP errors while a test runs.
 * Call `allow()` for 4xx responses the test triggers on purpose, then `expectClean()` at the end.
 */
export function watchPage(page: Page) {
  const problems: string[] = []
  const warnings: string[] = []
  const allowed: AllowedFailure[] = [...ALWAYS_ALLOWED]
  const httpErrors: { url: string; status: number }[] = []

  const isAllowed = (url: string, status: number) => {
    const path = new URL(url).pathname
    return allowed.some((a) => a.status === status && a.path.test(path))
  }

  page.on('console', (msg) => {
    const text = msg.text()
    if (msg.type() === 'error') {
      // Chrome logs every 4xx/5xx as "Failed to load resource"; those are judged by status below.
      if (text.startsWith('Failed to load resource')) return
      problems.push(`console.error: ${text}`)
    } else if (msg.type() === 'warning') {
      if (text.includes('React DevTools') || text.includes('[vite]')) return
      warnings.push(text)
    }
  })
  page.on('pageerror', (err) => problems.push(`page error: ${err.message}`))
  page.on('requestfailed', (req) => {
    const failure = req.failure()?.errorText ?? ''
    // Navigation cancels in-flight fetches; that is not a bug.
    if (failure.includes('ERR_ABORTED')) return
    problems.push(`request failed: ${req.method()} ${req.url()} ${failure}`)
  })
  page.on('response', (res) => {
    if (res.status() >= 400) httpErrors.push({ url: res.url(), status: res.status() })
  })

  return {
    allow(path: RegExp, status: number) {
      allowed.push({ path, status })
    },
    warnings,
    expectClean() {
      const bad = httpErrors.filter((e) => !isAllowed(e.url, e.status)).map((e) => `HTTP ${e.status}: ${e.url}`)
      expect([...problems, ...bad], 'console errors / failed requests').toEqual([])
      expect(warnings, 'console warnings').toEqual([])
    },
  }
}

/**
 * A Devices list filter that sits behind "More filters" (Category, Antivirus, Windows activation, Remote control,
 * Monitors, Wake from sleep, Orbit agent version): opens the popover if it is closed and returns the filter's select.
 */
export async function moreFilter(page: Page, name: string) {
  const group = page.getByRole('group', { name: 'More filters' })
  if ((await group.count()) === 0) await page.getByRole('button', { name: /^More filters/ }).click()
  await expect(group).toBeVisible()
  return page.getByRole('combobox', { name, exact: true })
}

/** Opens every closed drop-down section on the page (Agent updates, request 145); returns when all are open. */
export async function openAllSections(page: Page) {
  const closed = page.locator('[data-section] h2 > button[aria-expanded="false"]')
  for (let i = 0; i < 20 && (await closed.count()) > 0; i++) await closed.first().click()
}

/** Waits until data is loaded: no skeletons and no requests in flight. */
export async function settle(page: Page) {
  await page.waitForLoadState('networkidle')
  await expect(page.locator('.skeleton')).toHaveCount(0, { timeout: 15_000 })
  await page.waitForLoadState('networkidle')
}

/** Horizontal page scroll or elements that stick out past the right edge of the screen. */
export async function findOverflow(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const out: string[] = []
    const vw = document.documentElement.clientWidth
    if (document.documentElement.scrollWidth > vw + 1) out.push(`page scrolls sideways: ${document.documentElement.scrollWidth}px > ${vw}px`)
    const main = document.querySelector('main')
    if (main && main.scrollWidth > main.clientWidth + 1) out.push(`main scrolls sideways: ${main.scrollWidth}px > ${main.clientWidth}px`)

    // An element is fine if some ancestor scrolls or clips horizontally on purpose (tables, tab strips, truncate).
    const clippedByAncestor = (el: Element) => {
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (p.tagName === 'MAIN') return false
        const ox = getComputedStyle(p).overflowX
        if (ox === 'auto' || ox === 'scroll' || ox === 'hidden' || ox === 'clip') return true
      }
      return false
    }
    const describe = (el: Element) => {
      const text = (el.textContent ?? '').trim().replace(/\s+/g, ' ').slice(0, 60)
      const cls = typeof el.className === 'string' ? el.className.split(' ').slice(0, 4).join('.') : ''
      return `<${el.tagName.toLowerCase()} class="${cls}"> "${text}"`
    }
    for (const el of Array.from(document.querySelectorAll('main *, header *'))) {
      const r = el.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue
      const style = getComputedStyle(el)
      if (style.visibility === 'hidden' || style.position === 'fixed') continue
      // Screen-reader-only text is a 1px clipped box on purpose.
      if (style.position === 'absolute' && r.width <= 1 && r.height <= 1) continue
      if (r.right > vw + 1 && !clippedByAncestor(el)) {
        out.push(`sticks out ${Math.round(r.right - vw)}px: ${describe(el)}`)
        continue
      }
      // Text clipped inside its own box without an ellipsis (overflow hidden + no text-overflow).
      if (
        (style.overflowX === 'hidden' || style.overflowX === 'clip') &&
        style.textOverflow !== 'ellipsis' &&
        el.scrollWidth > el.clientWidth + 1 &&
        el.children.length === 0 &&
        (el.textContent ?? '').trim().length > 0
      )
        out.push(`text cut off: ${describe(el)}`)
    }
    return [...new Set(out)].slice(0, 20)
  })
}

export async function expectNoOverflow(page: Page, label: string) {
  // Polled: after a viewport change the layout switches on the next render (at phone width the sidebar gives way to
  // the menu drawer), so a single read right after setViewportSize could still see the desktop layout.
  await expect.poll(() => findOverflow(page), { message: `layout overflow on ${label}` }).toEqual([])
}

/** axe scan; returns only serious and critical violations. */
export async function seriousA11y(page: Page) {
  const results = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice']).analyze()
  return results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => ({
      id: v.id,
      impact: v.impact,
      help: v.help,
      nodes: v.nodes.slice(0, 5).map((n) => `${n.target.join(' ')} :: ${n.failureSummary?.split('\n').slice(0, 2).join(' ')}`),
    }))
}

export async function expectA11y(page: Page, label: string) {
  expect(await seriousA11y(page), `axe serious/critical on ${label}`).toEqual([])
}

// Common Hindi / Hinglish words. Matched as whole words, case-insensitive, plus any Devanagari letter.
const HINGLISH = [
  'hai', 'hain', 'nahi', 'nahin', 'karo', 'karein', 'kare', 'mein', 'sirf', 'abhi', 'karega', 'karegi', 'chahiye',
  'kya', 'kaise', 'kyun', 'wala', 'wali', 'gaya', 'gayi', 'raha', 'rahi', 'hoga', 'hogi', 'kripya', 'dekho', 'bhi',
  'aur', 'agar', 'lekin', 'toh', 'yahan', 'wahan', 'kuch', 'naya', 'purana', 'chalu', 'jaldi', 'theek', 'accha',
]
const HINGLISH_RE = new RegExp(`\\b(${HINGLISH.join('|')})\\b`, 'i')

/** Visible text plus placeholders, aria-labels and titles. */
export async function uiText(page: Page): Promise<string> {
  return page.evaluate(() => {
    const parts = [document.body.innerText]
    for (const el of Array.from(document.querySelectorAll('[placeholder],[aria-label],[title]'))) {
      for (const a of ['placeholder', 'aria-label', 'title']) {
        const v = el.getAttribute(a)
        if (v) parts.push(v)
      }
    }
    return parts.join('\n')
  })
}

export async function expectEnglishOnly(page: Page, label: string) {
  const text = await uiText(page)
  const hits = text
    .split('\n')
    .filter((line) => HINGLISH_RE.test(line) || /[ऀ-ॿ]/.test(line))
    .map((l) => l.trim().slice(0, 120))
  expect(hits, `Hindi/Hinglish text on ${label}`).toEqual([])
}

export async function screenshot(page: Page, name: string) {
  mkdirSync(SCREENSHOT_DIR, { recursive: true })
  await page.screenshot({
    path: join(SCREENSHOT_DIR, `${name}.png`),
    fullPage: true,
    animations: 'disabled',
    caret: 'hide',
    // The app scrolls inside <main>; let the page grow so the full-page shot has everything.
    style: 'html,body,#root{height:auto!important} main{overflow:visible!important}',
  })
}
