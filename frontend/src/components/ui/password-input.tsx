import { forwardRef, useCallback, useEffect, useRef, useState, type InputHTMLAttributes } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { HIDE_PASSWORDS_EVENT } from '@/lib/hide-passwords'
import { cn } from '@/lib/utils'
import { Input } from './form'
import { Tooltip, TooltipProvider } from './tooltip'

type PasswordInputProps = Omit<InputHTMLAttributes<HTMLInputElement>, 'type'> & {
  /** Whether the value shows as plain text (controlled). Leave out and the field keeps it itself. */
  shown?: boolean
  onShownChange?: (shown: boolean) => void
  /** "secret" for keys, tokens and SNMP passwords: the button says "Show secret" / "Hide secret". */
  kind?: 'password' | 'secret'
}

/**
 * Every password or secret field in Orbit: an eye button inside it shows or hides what was typed. The button never
 * submits the form, has a 44 px hit area (taller than the 32 px field, MASTER.md §8) and says what it does next.
 * The value is hidden again when its form is sent (Enter or a submit button), when a footer Save button calls
 * hidePasswords() (lib/hide-passwords.ts) and when a dialog closes (the field unmounts). Stored secrets are never put
 * into these fields, so the eye can only show what the person typed.
 */
export const PasswordInput = forwardRef<HTMLInputElement, PasswordInputProps>(function PasswordInput(
  { shown: shownProp, onShownChange, kind = 'password', className, disabled, ...props },
  ref,
) {
  const [own, setOwn] = useState(false)
  const shown = shownProp ?? own
  const field = useRef<HTMLInputElement | null>(null)
  const setRefs = useCallback(
    (el: HTMLInputElement | null) => {
      field.current = el
      if (typeof ref === 'function') ref(el)
      else if (ref) ref.current = el
    },
    [ref],
  )
  const setShown = useCallback(
    (next: boolean) => {
      if (shownProp === undefined) setOwn(next)
      onShownChange?.(next)
    },
    [shownProp, onShownChange],
  )

  // Hide again when the form is sent (whatever the answer) or a footer Save button calls hidePasswords().
  useEffect(() => {
    if (!shown) return
    const hide = () => setShown(false)
    const form = field.current?.form
    form?.addEventListener('submit', hide)
    document.addEventListener(HIDE_PASSWORDS_EVENT, hide)
    return () => {
      form?.removeEventListener('submit', hide)
      document.removeEventListener(HIDE_PASSWORDS_EVENT, hide)
    }
  }, [shown, setShown])

  const word = kind === 'secret' ? 'secret' : 'password'
  const label = shown ? `Hide ${word}` : `Show ${word}`
  return (
    <div className="relative">
      <Input
        ref={setRefs}
        {...props}
        disabled={disabled}
        type={shown ? 'text' : 'password'}
        // Edge draws its own eye in password fields; one is enough.
        className={cn('pr-11 [&::-ms-clear]:hidden [&::-ms-reveal]:hidden', className)}
      />
      {/* Its own provider: the "Confirm it's you" dialog renders in a separate React root without the app's one. */}
      <TooltipProvider delayDuration={300}>
        <Tooltip content={label}>
          <button
            type="button"
            aria-label={label}
            aria-pressed={shown}
            disabled={disabled}
            onClick={() => setShown(!shown)}
            className="absolute inset-y-0 right-0 flex w-11 items-center justify-center rounded-md text-subtle transition-colors duration-[120ms] before:absolute before:inset-x-0 before:-inset-y-1.5 before:content-[''] hover:text-text focus-visible:outline-offset-[-2px] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {shown ? <EyeOff className="size-4" aria-hidden /> : <Eye className="size-4" aria-hidden />}
          </button>
        </Tooltip>
      </TooltipProvider>
    </div>
  )
})
