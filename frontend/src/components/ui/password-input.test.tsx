// The eye button of every password and secret field: works without the app's tooltip provider (the "Confirm it's
// you" dialog has its own React root), says "secret" for keys, and hides the value again on submit / hidePasswords().
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { hidePasswords } from '@/lib/hide-passwords'
import { PasswordInput } from './password-input'

afterEach(cleanup)

describe('PasswordInput', () => {
  it('toggles without an app tooltip provider and keeps the field attributes', () => {
    render(<PasswordInput aria-label="Your password" autoComplete="current-password" defaultValue="abc" />)
    const field = screen.getByLabelText('Your password')
    expect(field).toHaveAttribute('type', 'password')
    const eye = screen.getByRole('button', { name: 'Show password' })
    expect(eye).toHaveAttribute('type', 'button')
    expect(eye).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(eye)
    expect(field).toHaveAttribute('type', 'text')
    expect(field).toHaveAttribute('autocomplete', 'current-password')
    expect(screen.getByRole('button', { name: 'Hide password' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('says "secret" for keys and SNMP passwords', () => {
    render(<PasswordInput aria-label="API token" kind="secret" />)
    fireEvent.click(screen.getByRole('button', { name: 'Show secret' }))
    expect(screen.getByLabelText('API token')).toHaveAttribute('type', 'text')
    expect(screen.getByRole('button', { name: 'Hide secret' })).toBeInTheDocument()
  })

  it('never sends the form and hides the value again when the form is sent', () => {
    const onSubmit = vi.fn((e: { preventDefault: () => void }) => e.preventDefault())
    render(
      <form onSubmit={onSubmit}>
        <PasswordInput aria-label="New password" />
        <PasswordInput aria-label="Confirm new password" />
        <button type="submit">Save</button>
      </form>,
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'Show password' })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByLabelText('New password')).toHaveAttribute('type', 'text')
    expect(screen.getByLabelText('Confirm new password')).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('New password')).toHaveAttribute('type', 'password')
    expect(screen.getByLabelText('Confirm new password')).toHaveAttribute('type', 'password')
  })

  it('hides the value when a footer Save button calls hidePasswords()', () => {
    render(<PasswordInput aria-label="Your password" />)
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(screen.getByLabelText('Your password')).toHaveAttribute('type', 'text')
    act(() => hidePasswords())
    expect(screen.getByLabelText('Your password')).toHaveAttribute('type', 'password')
  })

  it('tells a controlling parent when it hides', () => {
    const onShownChange = vi.fn()
    render(<PasswordInput aria-label="Password" shown onShownChange={onShownChange} />)
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'text')
    act(() => hidePasswords())
    expect(onShownChange).toHaveBeenCalledWith(false)
  })
})
