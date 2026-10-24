// Request 139: the antivirus notice on the device page and its "Show everything" dialog.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { ToastProvider } from '@/components/ui/toast'
import type { DeviceDetail } from '@/lib/types'
import type { AvGuides, AvRisk } from '@/lib/antivirus'
import { AntivirusNotice, GuideBody } from './antivirus-notice'

const guides: AvGuides = {
  short_affect: 'install, updates, self-repair, monitoring, remote control, blocks',
  may_affect: ['PC Helper may not install', 'Updates may fail or roll back'],
  guides: [
    {
      id: '360',
      name: '360 Total Security',
      steps: ['Open 360 Total Security.', 'Open Whitelist.'],
      folders: ['C:\\Program Files\\Orbit'],
      processes: ['OrbitMonitor.exe'],
      steps_checked: false,
      checked_note: 'Steps checked: not yet on a real PC. Menu names can differ a little between versions.',
      tested_note: 'Orbit has not been tested with 360 Total Security yet: it may still interfere.',
      after_step: 'After adding the trusted folders, open this PC\'s page in Orbit and click Update to latest or Repair PC Helper.',
      needs_action: true,
    },
  ],
}

vi.mock('@/lib/antivirus', async (orig) => ({
  ...(await orig<typeof import('@/lib/antivirus')>()),
  useAntivirusGuides: () => ({ data: guides }),
}))

const dev = (r: AvRisk | null) => ({ id: 1, av_risk: r }) as unknown as DeviceDetail
const show = (r: AvRisk | null) =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <AntivirusNotice d={dev(r)} />
      </ToastProvider>
    </MemoryRouter>,
  )

afterEach(cleanup)

describe('AntivirusNotice', () => {
  it('shows nothing for Defender only or no antivirus', () => {
    show({ name: 'Microsoft Defender Antivirus', known_product_id: 'defender', third_party: false, risk: 'none' })
    expect(screen.queryByTestId('av-notice')).toBeNull()
    cleanup()
    show(null)
    expect(screen.queryByTestId('av-notice')).toBeNull()
  })

  it('warns that the antivirus may block, then shows everything and the guide', () => {
    show({ name: '360 Total Security', known_product_id: '360', third_party: true, risk: 'may_block' })
    expect(screen.getByText(/360 Total Security is on this PC/)).toBeTruthy()
    expect(screen.getByText(/May affect: install, updates/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show everything' }))
    expect(screen.getByText('Updates may fail or roll back')).toBeTruthy()
    expect(screen.getByText('Open Whitelist.')).toBeTruthy()
    expect(screen.getByText('C:\\Program Files\\Orbit')).toBeTruthy()
    expect(screen.getByText(/not yet on a real PC/)).toBeTruthy()
    expect(screen.getByText(/has not been tested with 360 Total Security/)).toBeTruthy()
  })

  it('shows checked steps with screenshots, the video, the menu path and the vendor link', () => {
    const g = guides.guides[0]
    const checked = {
      ...g,
      steps_checked: true,
      checked_on: '2026-10-24',
      checked_version: '360 Total Security 12.0.0.1216',
      checked_note: 'Steps checked on 2026-10-24 with 360 Total Security 12.0.0.1216 on Windows 11.',
      step_images: [[{ src: '/av-guides/360/step-1.png', caption: 'The menu with Settings' }], []],
      video: '/av-guides/360/how-to.webm',
      vendor_help_url: 'https://www.360totalsecurity.com/en/help/360-total-security/',
      menu_path: 'Menu › Settings › Trust List › Add Directory',
    }
    render(
      <ToastProvider>
        <GuideBody g={checked} />
      </ToastProvider>,
    )
    const img = screen.getByAltText('The menu with Settings') as HTMLImageElement
    expect(img.getAttribute('src')).toBe('/av-guides/360/step-1.png')
    expect(img.getAttribute('loading')).toBe('lazy')
    expect(screen.getByTestId('av-guide-video').getAttribute('src')).toBe('/av-guides/360/how-to.webm')
    // The menu path is drawn as a trail: one item per menu, in order.
    const trail = screen.getByRole('navigation', { name: 'Where in 360 Total Security' })
    expect([...trail.querySelectorAll('li')].map((li) => li.textContent)).toEqual(['Menu', 'Settings', 'Trust List', 'Add Directory'])
    const link = screen.getByRole('link', { name: /Vendor's own help/ })
    expect(link.getAttribute('href')).toBe('https://www.360totalsecurity.com/en/help/360-total-security/')
    expect(link.getAttribute('rel')).toContain('noopener')
    // A click opens the full-size picture.
    fireEvent.click(screen.getByRole('button', { name: 'Enlarge: The menu with Settings' }))
    expect(screen.getAllByAltText('The menu with Settings')).toHaveLength(2)
  })

  it('is stronger when the last update was blocked', () => {
    show({
      name: '360 Total Security',
      known_product_id: '360',
      third_party: true,
      risk: 'blocked',
      last_error: "Access to the path 'C:\\Program Files\\Orbit\\policy.new' is denied",
    })
    expect(screen.getByText(/blocked PC Helper's last update or repair/)).toBeTruthy()
    expect(screen.getByText(/policy\.new/)).toBeTruthy()
  })
})
