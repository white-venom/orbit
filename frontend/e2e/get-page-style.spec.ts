// The public /get page keeps its night-sky look in both app themes: dark background, decorative sky hidden from
// screen readers, the download button visible, and no sideways scrolling at 1440 and 375 px.
import { expect, test } from '@playwright/test'
import { expectA11y, expectNoOverflow, settle } from './helpers'

for (const theme of ['light', 'dark'] as const) {
  for (const width of [1440, 375]) {
    test(`download page, ${theme} theme, ${width} px`, async ({ browser, baseURL }) => {
      const context = await browser.newContext({ baseURL, viewport: { width, height: 900 }, colorScheme: theme })
      await context.addInitScript((t) => {
        try {
          localStorage.setItem('orbit-theme', t)
        } catch {
          /* storage may be blocked */
        }
        document.documentElement.setAttribute('data-theme', t)
      }, theme)
      const page = await context.newPage()
      await page.goto('/get#code=K7P-4QX-M2')
      await settle(page)
      await expect(page.getByRole('heading', { name: 'Install Orbit on this PC', level: 1 })).toBeVisible()
      // A link when the server has Orbit Setup, else the same button greyed out with a note (the e2e server has none).
      await expect(
        page.getByRole('link', { name: 'Download Orbit Setup' }).or(page.getByRole('button', { name: 'Download Orbit Setup' })),
      ).toBeVisible()
      await expect(page.locator('.get-sky')).toHaveAttribute('aria-hidden', 'true')
      // Dark night sky even in the light theme.
      const bg = await page.locator('.get-page').evaluate((el) => getComputedStyle(el).backgroundImage)
      expect(bg).toContain('radial-gradient')
      // The site's pill above the headline, glowing step numbers and big headline.
      await expect(page.locator('.get-eyebrow')).toBeVisible()
      await expect(page.locator('.get-step-num')).toHaveCount(4)
      const h1Size = await page.locator('h1.get-title').evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
      expect(h1Size).toBe(width >= 768 ? 52 : 36)
      // Optional: save a screenshot when ORBIT_GET_SHOTS names a folder (for before/after checks).
      if (process.env.ORBIT_GET_SHOTS && theme === 'dark') {
        await page.screenshot({ path: `${process.env.ORBIT_GET_SHOTS}/${process.env.ORBIT_GET_TAG ?? 'shot'}-${width}.png`, fullPage: true })
      }
      await expectNoOverflow(page, `download page ${theme} ${width}px`)
      await expectA11y(page, `download page ${theme} ${width}px`)
      await context.close()
    })
  }
}
