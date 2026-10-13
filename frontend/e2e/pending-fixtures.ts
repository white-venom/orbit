// Pending-page fixtures for the T5 / T6 specs. The demo PC "Sales desk 26" (DESKTOP-7GH2K1Q) waits on Pending with
// what it sent in Orbit Setup, but features.spec.ts approves it: when it is no longer pending, the Pending list the
// page loads gets it back as a pending row (built from the real device), so these specs see the same list whatever
// ran before them. Nothing is written to the backend for it.
import { expect, type Page } from '@playwright/test'

type Row = Record<string, unknown>

export const SALES_DESK = { hostname: 'DESKTOP-7GH2K1Q', alias: 'Sales desk 26' }

/** The device id of a hostname (any state but retired). */
export async function deviceIdOf(page: Page, hostname: string): Promise<number> {
  for (const path of ['/api/devices/pending', '/api/devices?limit=500']) {
    const res = await page.request.get(path)
    expect(res.ok(), path).toBeTruthy()
    const row = ((await res.json()).items as Row[]).find((d) => d.hostname === hostname)
    if (row) return Number(row.id)
  }
  throw new Error(`${hostname} not found`)
}

/** Makes sure "Sales desk 26" is on the Pending list the page loads (see above). Call before page.goto('/pending'). */
export async function keepSalesDeskPending(page: Page): Promise<void> {
  const pending = (await (await page.request.get('/api/devices/pending')).json()).items as Row[]
  if (pending.some((d) => d.hostname === SALES_DESK.hostname)) return
  const id = await deviceIdOf(page, SALES_DESK.hostname)
  const detail = (await (await page.request.get(`/api/devices/${id}`)).json()) as Row
  const tree = (await (await page.request.get('/api/tree')).json()) as { id: number; name: string; code: string; rooms: { id: number; name: string; code: string }[] }[]
  const ho = tree.find((b) => b.code === 'HO')
  const sales = ho?.rooms.find((r) => r.code === 'R2')
  const asked = new Date(Date.now() - 2 * 3600_000).toISOString()
  const row: Row = {
    ...detail,
    state: 'pending',
    room_id: null,
    room_name: null,
    branch_id: null,
    branch_name: null,
    suggested_room_id: sales?.id ?? null,
    placement_note: `Requested in Orbit Setup: ${ho?.name ?? 'Head Office'} → ${sales?.name ?? 'Sales'}`,
    requested_at: asked,
    request_code: 'New PCs in Head Office',
    request_agent_version: '0.2.6',
    request_setup_version: '0.2.6',
    setup_request: {
      source: 'setup',
      sent_at: asked,
      hostname: SALES_DESK.hostname,
      notes: null,
      branch_id: ho?.id ?? null,
      branch_name: ho?.name ?? null,
      room_id: sales?.id ?? null,
      room_name: sales?.name ?? null,
    },
  }
  await page.route('**/api/devices/pending', async (route) => {
    const res = await route.fetch()
    const body = (await res.json()) as { items: Row[]; total: number }
    const items = body.items.some((d) => d.hostname === SALES_DESK.hostname) ? body.items : [row, ...body.items]
    await route.fulfill({ response: res, json: { ...body, items, total: items.length } })
  })
}
