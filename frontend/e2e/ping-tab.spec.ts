// The Ping tab on the device page (demo data). The ping API is mocked: the demo backend can't reach real PCs.
import { expect, test, type Page } from '@playwright/test'
import { apiLogin, expectA11y, expectEnglishOnly, expectNoOverflow, settle, watchPage } from './helpers'

const PC = 'HO-R1-PC01'

function reply(seq: number, target: string, ms: number | null) {
  return { seq, target, at: seq, ms, ttl: ms === null ? null : 128, status: ms === null ? 'timeout' : 'ok', detail: ms === null ? 'No answer' : null }
}

async function openTab(page: Page): Promise<number> {
  await apiLogin(page)
  const res = await page.request.get('/api/devices', { params: { q: PC, state: 'approved' } })
  const d = ((await res.json()).items as { id: number; hostname: string }[]).find((x) => x.hostname === PC)!
  await page.goto(`/devices/${d.id}`)
  await settle(page)
  await page.getByRole('tab', { name: 'Ping' }).click()
  await expect(page.getByRole('button', { name: 'Start', exact: true })).toBeVisible()
  return d.id
}

test('Ping tab: start, live results, stop, errors', async ({ page }) => {
  const watch = watchPage(page)
  let started: Record<string, unknown> | null = null
  let polls = 0
  const ip = { current: '' }
  await page.route('**/api/devices/*/ping', async (route) => {
    started = route.request().postDataJSON()
    ip.current = (started!.device_ips as string[])[0]
    await route.fulfill({
      json: {
        id: 'job1', state: 'running', kind: 'ping', source: 'server', device_id: 1, targets: [ip.current], port: null, count: 4,
        elapsed: 0, error: null, summary: {}, replies: [], next_seq: 0, hops: [],
      },
    })
  })
  await page.route('**/api/ping/jobs/job1**', async (route) => {
    polls++
    const url = route.request().url()
    if (route.request().method() === 'POST') {
      await route.fulfill({ json: { id: 'job1', state: 'stopped', kind: 'ping', source: 'server', device_id: 1, targets: [ip.current], port: null, count: 4, elapsed: 3, error: null, summary: {}, replies: [], next_seq: 3, hops: [] } })
      return
    }
    const after = Number(new URL(url).searchParams.get('after') ?? 0)
    const all = [reply(1, ip.current, 2.5), reply(2, ip.current, null), reply(3, ip.current, 4.5)]
    await route.fulfill({
      json: {
        id: 'job1', state: 'running', kind: 'ping', source: 'server', device_id: 1, targets: [ip.current], port: null, count: 4, elapsed: 3, error: null,
        summary: { [ip.current]: { sent: 3, received: 2, loss_pct: 33.3, min_ms: 2.5, avg_ms: 3.5, max_ms: 4.5, jitter_ms: 2, last_error: 'No answer' } },
        replies: all.filter((r) => r.seq > after), next_seq: 3, hops: [],
      },
    })
  })
  await openTab(page)
  await expect(page.getByText('Many PCs block ping')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Stop', exact: true })).toBeDisabled()
  await expectNoOverflow(page, 'ping tab form')
  await page.getByLabel('Other address').fill('192.168.1.1')
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByRole('status').or(page.getByText('Running…')).first()).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Answering' }).first()).toBeVisible({ timeout: 8000 })
  await expect(page.getByRole('cell', { name: 'No answer' })).toBeVisible()
  await expect(page.getByText('33.3', { exact: false }).first()).toBeVisible()
  expect(started).toMatchObject({ source: 'server', kind: 'ping', extra: '192.168.1.1', count: 4, interval: 1, timeout: 2, size: 32 })
  expect(polls).toBeGreaterThan(0)
  await expectA11y(page, 'ping results')
  await expectEnglishOnly(page, 'ping tab')
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByText('Results: Stopped')).toBeVisible()
  watch.expectClean()
})

test('Ping tab: port check form and a refusal from the server', async ({ page }) => {
  await page.route('**/api/devices/*/ping', async (route) => {
    await route.fulfill({ status: 422, json: { detail: "'8.8.8.8' is outside the office. Only office (private) addresses can be pinged", code: 'validation_error' } })
  })
  await openTab(page)
  await page.getByLabel('What to do').selectOption('port')
  await expect(page.getByLabel('Port', { exact: true })).toHaveValue('3389')
  await page.getByLabel('Port', { exact: true }).selectOption('other')
  await page.getByLabel('Port number').fill('70000')
  await expect(page.getByText('Port must be a number from 1 to 65535.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Start', exact: true })).toBeDisabled()
  await page.getByLabel('Port number').fill('8080')
  await page.getByLabel('Other address').fill('8.8.8.8')
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('outside the office')).toBeVisible()
  await expectA11y(page, 'ping form with an error')
})

test('Ping tab: trace route is offered only when it runs from this PC', async ({ page }) => {
  const watch = watchPage(page)
  await openTab(page)
  const what = page.getByLabel('What to do')
  await expect(page.getByText('Trace route runs from the PC', { exact: false })).toBeVisible()
  await expect(what.locator('option[value="trace"]')).toHaveCount(0)
  await page.getByLabel('From').selectOption('pc')
  await expect(what.locator('option[value="trace"]')).toHaveCount(1)
  await expect(page.getByText('Trace route runs from the PC', { exact: false })).toHaveCount(0)
  watch.expectClean()
})
