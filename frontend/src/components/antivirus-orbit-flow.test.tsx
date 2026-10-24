// Request 139: the "How it looks in Orbit" section (video + screenshots) on the Antivirus guides page.
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { ORBIT_FLOW_STEPS, OrbitFlowSection } from './antivirus-orbit-flow'

afterEach(cleanup)

describe('OrbitFlowSection', () => {
  it('shows the video and every screenshot lazily with a caption', () => {
    const { container } = render(<OrbitFlowSection />)
    expect(screen.getByRole('heading', { name: 'How it looks in Orbit' })).toBeInTheDocument()
    const video = container.querySelector('video')
    expect(video).not.toBeNull()
    expect(video!.getAttribute('preload')).toBe('none')
    expect(video!.querySelector('source')!.getAttribute('src')).toBe('/av-guides/orbit/orbit-av-notice.webm')
    const imgs = screen.getAllByRole('img')
    expect(imgs).toHaveLength(ORBIT_FLOW_STEPS.length)
    for (const img of imgs) {
      expect(img.getAttribute('loading')).toBe('lazy')
      expect(img.getAttribute('src')).toMatch(/^\/av-guides\/orbit\/orbit-step-\d+\.png$/)
    }
    expect(screen.getByText(/Filter "May block Orbit"/, { selector: 'figcaption' })).toBeInTheDocument()
  })
})
