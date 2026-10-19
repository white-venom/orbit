import { test, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { apiLogin, setTheme, settle, expectNoOverflow, expectA11y, type Theme } from './helpers'

/**
 * Proof for the UI tidy-up (docs/project/PLACEMENT-PLAN.md §9): screenshots at 1440 and 375 px, light and dark, plus
 * an inventory of every button, link, heading, column header and form control on the page. Run it once before the
 * change (UI_TIDY_PHASE=before) and once after (default), then compare with `node e2e/ui-tidy-diff.mjs`.
 * Run with `--output test-results/_pw` so Playwright's own clean-up does not remove the proof folder.
 */
const PHASE = process.env.UI_TIDY_PHASE ?? 'after'
const OUT = join(dirname(fileURLToPath(import.meta.url)), '..', 'test-results', 'ui-tidy')

// A path starting with device: is a device page, found by hostname (ids differ between runs).
const PAGES = [
  { name: 'overview', path: '/' },
  { name: 'devices', path: '/devices' },
  { name: 'device-rdp', path: 'device:HO-SR-RDP01' },
  { name: 'device-pc', path: 'device:pc' },
  { name: 'pending', path: '/pending' },
  { name: 'alerts', path: '/alerts' },
  { name: 'rdp', path: '/rdp' },
  { name: 'placement', path: '/placement' },
  { name: 'lines', path: '/lines' },
  // The remaining pages (P2.17), tidied in batches of 3; UI_TIDY_ONLY picks the batch.
  { name: 'logins', path: '/logins' },
  { name: 'security', path: '/security' },
  { name: 'firewalls', path: '/firewalls' },
  { name: 'networks', path: '/networks' },
  { name: 'network-devices', path: '/network-devices' },
  { name: 'usage', path: '/usage' },
  { name: 'jobs', path: '/control/jobs' },
  { name: 'scripts', path: '/control/scripts' },
  { name: 'software', path: '/control/software' },
  { name: 'power', path: '/control/power' },
  { name: 'messages', path: '/control/messages' },
  { name: 'windows-updates', path: '/control/windows-updates' },
  { name: 'restrictions', path: '/control/restrictions' },
  { name: 'work-hours', path: '/reports/work-hours' },
  { name: 'app-usage', path: '/reports/app-usage' },
  { name: 'copy-paste', path: '/reports/copy-paste' },
  { name: 'compliance', path: '/reports/compliance' },
  { name: 'locations', path: '/admin/locations' },
  { name: 'install-codes', path: '/admin/install-codes' },
  { name: 'staff', path: '/admin/staff' },
  { name: 'categories', path: '/admin/categories' },
  { name: 'pc-helper', path: '/admin/pc-helper' },
  { name: 'agent-updates', path: '/admin/agent-updates' },
  { name: 'audit', path: '/admin/audit' },
  { name: 'settings', path: '/settings' },
  { name: 'map', path: '/map' },
  { name: 'duplicates', path: '/devices-duplicates' },
]
// UI_TIDY_ONLY=pending,alerts runs just those pages.
const ONLY = process.env.UI_TIDY_ONLY?.split(',')

async function resolvePath(page: Page, path: string): Promise<string> {
  if (!path.startsWith('device:')) return path
  const want = path.slice('device:'.length)
  const res = await page.request.get('/api/devices?limit=500')
  const items = ((await res.json()).items ?? []) as { id: number; hostname: string; type: string; state?: string }[]
  const d = want === 'pc' ? items.find((x) => x.type === 'pc' && (x.state ?? 'approved') === 'approved') : items.find((x) => x.hostname === want)
  if (!d) throw new Error('no demo device for ' + path)
  return '/devices/' + d.id
}

/** Everything a person can read or press on the page, as plain strings (numbers and times blurred). */
async function inventory(page: Page): Promise<string[]> {
  const items = await page.evaluate(() => {
    const out: string[] = []
    const clean = (s: string | null | undefined) => (s ?? '').replace(/\s+/g, ' ').trim()
    const add = (kind: string, s: string | null | undefined) => {
      const t = clean(s)
      if (t) out.push(`${kind}: ${t}`)
    }
    // The page itself plus any open popover (Radix puts those outside <main>).
    const roots = [document.querySelector('main') ?? document.body, ...Array.from(document.querySelectorAll('[data-radix-popper-content-wrapper]'))]
    const all = (sel: string) => roots.flatMap((r) => Array.from(r.querySelectorAll(sel)))
    for (const el of all('h1,h2,h3,h4')) add('heading', el.textContent)
    for (const el of all('button,[role="button"]')) add('button', el.getAttribute('aria-label') ?? el.textContent)
    for (const el of all('a')) add(`link ${el.getAttribute('href')}`, el.getAttribute('aria-label') ?? el.textContent)
    for (const el of all('th')) add('column', el.textContent)
    for (const el of all('select')) {
      add('select', el.getAttribute('aria-label'))
      for (const o of Array.from(el.querySelectorAll('option'))) add(`option of ${el.getAttribute('aria-label')}`, o.textContent)
    }
    for (const el of all('input,textarea')) add('input', el.getAttribute('aria-label') ?? el.getAttribute('placeholder'))
    return out
  })
  return items.map((s) => s.replace(/\b(just now|\d+\s*\w+ ago)\b/g, '<time>').replace(/\d+/g, '#'))
}

async function save(name: string, tag: string, items: string[]) {
  mkdirSync(OUT, { recursive: true })
  writeFileSync(join(OUT, `inventory-${PHASE}-${name}-${tag}.json`), JSON.stringify([...new Set(items)].sort(), null, 1))
}

async function shot(page: Page, name: string) {
  mkdirSync(OUT, { recursive: true })
  await page.screenshot({
    path: join(OUT, `${PHASE}-${name}.png`),
    fullPage: true,
    animations: 'disabled',
    caret: 'hide',
    style: 'html,body,#root{height:auto!important} main{overflow:visible!important}',
  })
}

/** Opens the "More filters" popover when the page has one (the after state); harmless before. */
async function openMoreFilters(page: Page) {
  const trigger = page.getByRole('button', { name: /^More filters/ })
  if ((await trigger.count()) > 0) {
    await trigger.click()
    await page.getByRole('group', { name: 'More filters' }).waitFor()
  }
}

test.describe('ui tidy proof', () => {
  for (const p of PAGES.filter((x) => !ONLY || ONLY.includes(x.name))) {
    test(`${p.name}: screenshots and inventory`, async ({ page }) => {
      await apiLogin(page)
      await page.goto(await resolvePath(page, p.path))
      await settle(page)
      for (const theme of ['light', 'dark'] as Theme[]) {
        await setTheme(page, theme)
        await settle(page)
        for (const [w, h] of [
          [1440, 900],
          [375, 812],
        ]) {
          await page.setViewportSize({ width: w, height: h })
          await settle(page)
          await shot(page, `${p.name}-${w}-${theme}`)
          if (theme === 'light') {
            await save(p.name, String(w), await inventory(page))
            if (p.name === 'devices') {
              await openMoreFilters(page)
              const more = await inventory(page)
              await save(p.name, `${w}-more`, more)
              await shot(page, `${p.name}-${w}-${theme}-more-filters`)
              await page.keyboard.press('Escape')
            }
          }
          await expectNoOverflow(page, `${p.name} ${w} ${theme}`)
        }
        await page.setViewportSize({ width: 1440, height: 900 })
        await settle(page)
        // The before state may carry old axe findings that the tidy-up fixes; only the after state must be clean.
        await expectA11y(page, `${p.name} ${theme}`).catch((e) => {
          if (PHASE !== 'before') throw e
        })
      }
    })
  }
})


