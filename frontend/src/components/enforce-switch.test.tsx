// Report only by default (23 Oct 2026): the "Enforce the blocks on this PC" switch, and "Always" in the unlock and
// exception dialogs (request 159).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { ToastProvider } from '@/components/ui/toast'
import { restrictionsApi, type CatalogSetting, type DeviceRestrictions, type DeviceSetting, type EnforceState } from '@/lib/restrictions'
import { EnforceSwitch } from './enforce-switch'
import { ExceptionDialog, UnlockDialog } from './restrictions-card'

const wrap = (ui: ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ToastProvider>{ui}</ToastProvider>
    </QueryClientProvider>,
  )

const setting = { key: 'usb_storage', label: 'USB storage', mode: 'enforce', value: 'blocked', ssids: [], sites: [], held: false } as unknown as DeviceSetting
const r = {
  device_id: 7,
  hostname: 'UG-103-PC01',
  unlock_max_minutes: 240,
  settings: [setting],
  can_enforce: true,
} as unknown as DeviceRestrictions
const catalog = [
  { key: 'usb_storage', label: 'USB storage', values: [{ value: 'blocked', label: 'Blocked' }], modes: ['off', 'report', 'enforce'] },
] as unknown as CatalogSetting[]
const off: EnforceState = {
  device_id: 7,
  hostname: 'UG-103-PC01',
  on: false,
  profile_id: 3,
  profile: 'Pilot blocks',
  held: ['usb_storage'],
  reason: null,
  until: null,
  set_by: null,
  set_at: null,
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('EnforceSwitch', () => {
  it('is report only by default and switches on with a reason', async () => {
    const spy = vi.spyOn(restrictionsApi, 'setEnforce').mockResolvedValue({ ...off, on: true })
    wrap(<EnforceSwitch r={r} e={off} catalog={catalog} onDone={() => {}} />)
    expect(screen.getByText('Report only')).toBeTruthy()
    expect(screen.getByText(/Would enforce when switched on: USB storage/)).toBeTruthy()
    const sw = screen.getByRole('switch', { name: /Enforce the blocks on this PC/ }) as HTMLInputElement
    expect(sw.checked).toBe(false)
    fireEvent.click(sw)
    fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Pilot PC' } })
    fireEvent.click(screen.getByRole('button', { name: 'Enforce' }))
    await waitFor(() => expect(spy).toHaveBeenCalledWith(7, { reason: 'Pilot PC', until: null }))
  })

  it('is read only without the right', () => {
    wrap(<EnforceSwitch r={{ ...r, can_enforce: false }} e={off} catalog={catalog} onDone={() => {}} />)
    expect((screen.getByRole('switch') as HTMLInputElement).disabled).toBe(true)
  })
})

describe('Always (request 159)', () => {
  it('the unlock dialog offers Always and sends it', async () => {
    const spy = vi.spyOn(restrictionsApi, 'unlock').mockResolvedValue({ setting_label: 'USB storage', until: '2100-01-01T00:00:00Z', job_id: 1 } as never)
    wrap(<UnlockDialog r={r} setting={setting} onClose={() => {}} onDone={() => {}} />)
    fireEvent.change(screen.getByLabelText('For how long'), { target: { value: '-1' } })
    fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Scanner PC' } })
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    await waitFor(() => expect(spy).toHaveBeenCalledWith(7, { setting: 'usb_storage', always: true, reason: 'Scanner PC' }))
  })

  it('the exception dialog offers Always and sends no end', async () => {
    const spy = vi.spyOn(restrictionsApi, 'setException').mockResolvedValue({ setting_label: 'USB storage' } as never)
    wrap(<ExceptionDialog r={r} catalog={catalog} onClose={() => {}} onDone={() => {}} />)
    fireEvent.click(screen.getByLabelText('Always (until I remove it)'))
    expect((screen.getByLabelText('Ends on') as HTMLInputElement).disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'KYC scanner' } })
    fireEvent.click(screen.getByRole('button', { name: /Save/ }))
    await waitFor(() => expect(spy).toHaveBeenCalled())
    const body = spy.mock.calls[0][1]
    expect(body.always).toBe(true)
    expect(body.until).toBeUndefined()
  })
})
