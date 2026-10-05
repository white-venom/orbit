import { expect, test } from '@playwright/test'
import { ADMIN, apiLogin, logoutViaMenu, uiLogin, watchPage } from './helpers'

test.describe('sign in and sign out', () => {
  test('wrong password shows a message, right password signs in, log out signs out', async ({ page }) => {
    const watch = watchPage(page)
    watch.allow(/\/api\/auth\/login$/, 401)
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

    await uiLogin(page, ADMIN.username, 'not-the-password')
    await expect(page.getByRole('alert')).toHaveText('Wrong username or password.')
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

    await page.getByLabel('Password', { exact: true }).fill(ADMIN.password)
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()

    await logoutViaMenu(page)
    // The cookie is gone: a reload stays on the sign-in form.
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    watch.expectClean()
  })

  test('sign-in button stays disabled until both fields are filled', async ({ page }) => {
    await page.goto('/')
    const button = page.getByRole('button', { name: 'Sign in' })
    await expect(button).toBeDisabled()
    await page.getByLabel('Username').fill('admin')
    await expect(button).toBeDisabled()
    await page.getByLabel('Password', { exact: true }).fill('x')
    await expect(button).toBeEnabled()
  })

  test('when the session is gone the app goes back to the sign-in form', async ({ page }) => {
    const watch = watchPage(page)
    await apiLogin(page)
    await page.goto('/devices')
    await expect(page.getByRole('heading', { level: 1, name: 'Devices' })).toBeVisible()

    // Session removed behind the app's back (expired cookie, logout in another tab …).
    await page.context().clearCookies()
    watch.allow(/^\/api\/.+/, 401)
    await page.getByRole('button', { name: 'Refresh' }).click()
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

    // Signing in again brings the user back to the page they were on.
    await uiLogin(page)
    await expect(page.getByRole('heading', { level: 1, name: 'Devices' })).toBeVisible()
    await expect(page).toHaveURL(/\/devices$/)
    watch.expectClean()
  })

  test('logging out in one tab signs out the other tab on its next request', async ({ page, context }) => {
    const watch = watchPage(page)
    watch.allow(/^\/api\/.+/, 401)
    await apiLogin(page)
    await page.goto('/firewalls')
    await expect(page.getByRole('heading', { level: 1, name: 'Firewalls' })).toBeVisible()
    const other = await context.newPage()
    await other.goto('/settings')
    await logoutViaMenu(other)
    await other.close()
    await page.getByRole('button', { name: 'Refresh' }).click()
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    watch.expectClean()
  })
})
