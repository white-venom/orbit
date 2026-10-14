// The shared PC name block (request 103): PC name with the user under it, nothing extra when the user is unknown.
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { PcName, PcUserLine } from './pc-name'

afterEach(cleanup)

describe('PcName', () => {
  it('shows the PC name and the user under it', () => {
    render(<PcName name="DESKTOP-1SN61KF" user="Sujeet Kansal" />)
    expect(screen.getByText('DESKTOP-1SN61KF')).toBeTruthy()
    const user = screen.getByText('Sujeet Kansal')
    expect(user.getAttribute('title')).toBe('User: Sujeet Kansal')
    expect(user.className).toContain('truncate')
  })

  it('shows no user line when the user is empty or unknown', () => {
    const { container, rerender } = render(<PcName name="WIN-1" user={null} />)
    expect(container.querySelectorAll('[title^="User:"]').length).toBe(0)
    rerender(<PcName name="WIN-1" user="   " />)
    expect(container.querySelectorAll('[title^="User:"]').length).toBe(0)
  })

  it('keeps a custom name line and still adds the user', () => {
    render(
      <PcName name="WIN-1" user="Neha Verma">
        <b>Reception 1</b>
      </PcName>,
    )
    expect(screen.getByText('Reception 1')).toBeTruthy()
    expect(screen.getByText('Neha Verma')).toBeTruthy()
  })

  it('PcUserLine renders nothing without a user', () => {
    const { container } = render(<PcUserLine user={undefined} />)
    expect(container.firstChild).toBeNull()
  })
})
