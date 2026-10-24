// Request 139: records the short videos and screenshots of the antivirus flow shown on Admin > Antivirus guides.
// Skipped unless ORBIT_RECORD_MEDIA=1, so normal test runs never record. Output: frontend/public/av-guides/orbit/.
// Run: ORBIT_RECORD_MEDIA=1 npx playwright test e2e/media --output test-results/_pwvid
import { chromium, expect, test, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apiLogin } from '../helpers'

const here = path.dirname(fileURLToPath(import.meta.url))
const OUT = path.resolve(here, '../../public/av-guides/orbit')
const SIZE = { width: 1366, height: 768 }
const BASE = `http://127.0.0.1:${process.env.ORBIT_E2E_WEB_PORT ?? '5180'}`

test.skip(process.env.ORBIT_RECORD_MEDIA !== '1', 'Only runs when recording media (ORBIT_RECORD_MEDIA=1)')

const pause = (page: Page, ms = 900) => page.waitForTimeout(ms)
async function light(page: Page) {
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
}

test('record the antivirus flow in Orbit', async ({ page: seed }) => {
  test.setTimeout(240_000)
  fs.mkdirSync(OUT, { recursive: true })
  await apiLogin(seed)
  const state = await seed.context().storageState()
  const browser = await chromium.launch({ slowMo: 300 })
  const tmp = path.join(OUT, '_tmp')
  const captions: { file: string; caption: string }[] = []
  let n = 0
  const shot = async (page: Page, caption: string) => {
    n += 1
    const file = `orbit-step-${n}.png`
    await page.screenshot({ path: path.join(OUT, file) })
    captions.push({ file, caption })
  }

  // 1. The notice flow
  const ctx = await browser.newContext({
    baseURL: BASE,
    storageState: state,
    viewport: SIZE,
    colorScheme: 'light',
    locale: 'en-IN',
    timezoneId: 'Asia/Kolkata',
    permissions: ['clipboard-read', 'clipboard-write'],
    recordVideo: { dir: tmp, size: { width: 1366, height: 768 } },
  })
  ctx.setDefaultTimeout(15_000)
  const page = await ctx.newPage()
  await page.goto('/devices')
  await light(page)
  await expect(page.getByRole('table')).toBeVisible()
  await pause(page)
  await shot(page, 'The Devices list. Open "More filters".')
  await page.getByRole('button', { name: /^More filters/ }).click()
  await page.getByRole('combobox', { name: 'May block Orbit', exact: true }).selectOption('may_block')
  await expect(page).toHaveURL(/av_risk=may_block/)
  await pause(page, 1200)
  await page.getByRole('button', { name: 'Close' }).first().click()
  await expect(page.getByRole('group', { name: 'More filters' })).toHaveCount(0)
  await pause(page, 1200)
  await shot(page, 'Filter "May block Orbit": only PCs with an antivirus that can block PC Helper.')
  await page.getByText('BR1-R2-PC08', { exact: true }).first().click()
  const notice = page.getByTestId('av-notice')
  await expect(notice).toContainText('360 Total Security is on this PC')
  await pause(page, 1500)
  await shot(page, 'The PC page shows a notice: 360 Total Security may block PC Helper.')
  await notice.getByRole('button', { name: 'Show everything' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('PC Helper may not install')).toBeVisible()
  await pause(page, 1500)
  await shot(page, '"Show everything": what it may affect and the steps for 360 Total Security.')
  await dialog.getByText(/Whitelist/).first().scrollIntoViewIfNeeded()
  await pause(page, 1200)
  const copies = dialog.getByRole('button', { name: /^Copy / })
  const count = Math.min(await copies.count(), 3)
  for (let i = 0; i < count; i++) {
    await copies.nth(i).click()
    await pause(page, 900)
    if (i === 0) await shot(page, 'Copy each folder path with its Copy button, then paste it into the antivirus trusted list.')
  }
  await page.keyboard.press('Escape')
  await pause(page)
  const update = page.getByRole('button', { name: /Update to latest/ })
  if ((await update.count()) > 0) {
    await update.first().scrollIntoViewIfNeeded()
    await update.first().click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await pause(page, 1800)
    await shot(page, 'After trusting the folders, click "Update to latest" (or Repair PC Helper) on the PC page.')
    await page.keyboard.press('Escape') // never confirmed
  } else {
    await pause(page, 1200)
    await shot(page, 'After trusting the folders, use "Update to latest" or "Repair PC Helper" on the PC page.')
  }
  await pause(page)
  const v1 = page.video()
  await ctx.close()
  await v1!.saveAs(path.join(OUT, 'orbit-av-notice.webm'))

  // 2. The guides page
  const ctx2 = await browser.newContext({
    baseURL: BASE,
    storageState: state,
    viewport: SIZE,
    colorScheme: 'light',
    locale: 'en-IN',
    timezoneId: 'Asia/Kolkata',
    recordVideo: { dir: tmp, size: { width: 1366, height: 768 } },
  })
  ctx2.setDefaultTimeout(15_000)
  const p2 = await ctx2.newPage()
  await p2.goto('/admin/antivirus-guides')
  await light(p2)
  await expect(p2.getByRole('heading', { name: 'Antivirus guides' })).toBeVisible()
  await pause(p2, 1500)
  await shot(p2, 'Admin > Antivirus guides: a guide for each antivirus product.')
  await p2.getByLabel('Search antivirus guides').pressSequentially('quick', { delay: 150 })
  await pause(p2, 1200)
  await p2.getByRole('button', { name: /Quick Heal/ }).click()
  await expect(p2.getByText('Folders to trust')).toBeVisible()
  await pause(p2, 2500)
  await shot(p2, 'Search a product, open it, and follow the steps (Quick Heal shown).')
  await pause(p2, 1500)
  const v2 = p2.video()
  await ctx2.close()
  await v2!.saveAs(path.join(OUT, 'orbit-av-guides-page.webm'))
  await browser.close()
  fs.rmSync(tmp, { recursive: true, force: true })
  fs.writeFileSync(path.join(OUT, 'captions.json'), JSON.stringify(captions, null, 2) + '\n')
})

