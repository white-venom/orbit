import { expect, test, type Page } from '@playwright/test'
import { apiLogin, settle } from './helpers'

// Request 146: "Update to latest" next to the Agent version on the device page's Status card. The update itself is
// mocked here (the backend path is covered by backend/tests/test_update_to_latest.py): the device page is patched to
// an old PC Helper with remote control linked, and the two update-to-latest calls are answered by the test.

const PLAN = {
  outdated: true,
  can_update: true,
  blocker: null,
  current_version: '0.2.6',
  target_version: '0.7.3',
  path: 'repair',
  market_hours: false,
  market_hours_note: null,
  warning_text: 'IT is updating Orbit on this PC now.',
}

async function deviceId(page: Page, hostname: string): Promise<number> {
  const res = await page.request.get(`/api/devices?q=${hostname}`)
  const body = (await res.json()) as { items: { id: number; hostname: string }[] }
  const d = body.items.find((x) => x.hostname === hostname)
  expect(d, hostname).toBeTruthy()
  return d!.id
}

test('Update to latest: a warning, the typed word, then the update starts', async ({ page }) => {
  await apiLogin(page)
  const id = await deviceId(page, 'HO-R1-PC01')
  const posts: unknown[] = []
  await page.route(new RegExp(`/api/devices/${id}$`), async (route) => {
    const res = await route.fetch()
    const body = await res.json()
    body.agent_version = '0.2.6'
    body.remote = { ...(body.remote ?? {}), mesh_node_id: 'node//e2e' }
    await route.fulfill({ response: res, json: body })
  })
  await page.route(`**/api/devices/${id}/agent/update-to-latest`, async (route) => {
    if (route.request().method() === 'POST') {
      posts.push(route.request().postDataJSON())
      await route.fulfill({
        json: {
          started: true,
          path: 'repair',
          message: 'Repair PC Helper started; it installs the latest PC Helper (2 to 6 minutes). The people signed in on the PC were told.',
          job_id: 7,
          from_version: '0.2.6',
          to_version: '0.7.3',
          market_hours_overridden: false,
          warning_sent: true,
          warning_note: 'The people signed in on the PC were told',
        },
      })
    } else {
      await route.fulfill({ json: PLAN })
    }
  })
  await page.goto(`/devices/${id}`)
  await settle(page)
  const status = page.locator('div.rounded-lg', { has: page.getByRole('heading', { name: 'Status', exact: true }) }).first()
  await expect(status).toContainText('0.2.6')
  await status.getByRole('button', { name: /Update to latest \(0\.7\.3\)/ }).click()
  const dlg = page.getByRole('dialog', { name: /Update PC Helper on HO-R1-PC01/ })
  await expect(dlg).toContainText('Nothing restarts the PC.')
  await expect(dlg).toContainText('even on a trading PC during market hours')
  const go = dlg.getByRole('button', { name: 'Update now' })
  await expect(go).toBeDisabled()
  await dlg.getByLabel('Type update to confirm').fill('update')
  await expect(go).toBeEnabled()
  await go.click()
  await expect(dlg).toContainText('Repair PC Helper started')
  expect(posts).toEqual([{ confirm: 'update' }])
})
