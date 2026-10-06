import { expect, test } from '@playwright/test'
import { apiLogin, expectA11y, watchPage } from './helpers'

test.describe('resizable and collapsible side panels', () => {
  test.use({ viewport: { width: 1440, height: 900 } })

  test('main sidebar resizes, collapses and remembers both', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/')
    const aside = page.locator('aside').first()
    const handle = page.getByRole('separator', { name: 'Resize sidebar' })
    await expect(handle).toBeVisible()
    const start = (await aside.boundingBox())!.width

    // Drag the edge 80 px to the right.
    const box = (await handle.boundingBox())!
    await page.mouse.move(box.x + box.width / 2, box.y + 200)
    await page.mouse.down()
    await page.mouse.move(box.x + box.width / 2 + 80, box.y + 200, { steps: 5 })
    await page.mouse.up()
    const wider = (await aside.boundingBox())!.width
    expect(wider).toBeGreaterThan(start + 60)

    // Keyboard works too.
    await handle.focus()
    await page.keyboard.press('ArrowLeft')
    expect((await aside.boundingBox())!.width).toBeLessThan(wider)

    // Collapse to icons, reload, still collapsed.
    await page.getByRole('button', { name: 'Collapse sidebar' }).click()
    expect((await aside.boundingBox())!.width).toBeLessThan(70)
    await page.reload()
    await expect(page.getByRole('button', { name: 'Expand sidebar' })).toBeVisible()
    expect((await aside.boundingBox())!.width).toBeLessThan(70)

    // Expand again; the chosen width comes back. Double-click resets to the default.
    await page.getByRole('button', { name: 'Expand sidebar' }).click()
    expect((await aside.boundingBox())!.width).toBeGreaterThan(start)
    await page.getByRole('separator', { name: 'Resize sidebar' }).dblclick()
    expect(Math.round((await aside.boundingBox())!.width)).toBe(Math.round(start))
    await expectA11y(page, 'sidebar')
    watch.expectClean()
  })

  test('device tree panel resizes and collapses', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/devices')
    const tree = page.getByRole('tree', { name: 'Branches and rooms' })
    await expect(tree).toBeVisible()
    const handle = page.getByRole('separator', { name: 'Resize branches and rooms' })
    const before = (await tree.boundingBox())!.width
    await handle.focus()
    await page.keyboard.press('End')
    expect((await tree.boundingBox())!.width).toBeGreaterThan(before + 100)

    await page.getByRole('button', { name: 'Hide branches and rooms' }).click()
    await expect(tree).toBeHidden()
    await page.reload()
    await expect(page.getByRole('button', { name: 'Show branches and rooms' })).toBeVisible()
    await page.getByRole('button', { name: 'Show branches and rooms' }).click()
    await expect(tree).toBeVisible()
    await page.getByRole('separator', { name: 'Resize branches and rooms' }).dblclick()
    await expectA11y(page, 'devices tree panel')
    watch.expectClean()
  })
})

test.describe('the window itself never scrolls', () => {
  // A short window: long pages must scroll inside the main area only. Hidden helper text (sr-only, absolute) deep in a
  // long table used to make the whole window scrollable and left an empty grey band under the app (5 Oct 2026).
  test.use({ viewport: { width: 1280, height: 360 } })

  test('long pages scroll inside the app, not the window', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    for (const path of ['/pending', '/devices', '/security', '/admin/audit']) {
      await page.goto(path)
      await expect(page.locator('main')).toBeVisible()
      await page.waitForLoadState('networkidle')
      const overflow = await page.evaluate(() => document.scrollingElement!.scrollHeight - window.innerHeight)
      expect(overflow, `${path}: the window scrolls by ${overflow}px`).toBeLessThanOrEqual(1)
    }
    watch.expectClean()
  })
})
