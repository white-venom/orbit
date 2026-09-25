import { forwardRef, useId, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from 'react'
import * as CheckboxPrimitive from '@radix-ui/react-checkbox'
import { AlertCircle, Check, ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

const control =
  'h-8 w-full rounded-md border border-border-strong bg-surface px-2.5 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring disabled:cursor-not-allowed disabled:opacity-60 dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input(
  { className, ...props },
  ref,
) {
  return <input ref={ref} className={cn(control, className)} {...props} />
})

export const NativeSelect = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(
  function NativeSelect({ className, children, ...props }, ref) {
    return (
      <div className="relative">
        <select ref={ref} className={cn(control, 'appearance-none pr-8', className)} {...props}>
          {children}
        </select>
        <ChevronDown className="pointer-events-none absolute right-2 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
      </div>
    )
  },
)

/** Label above, control, helper or error below (MASTER.md §8). */
export function Field({
  label,
  help,
  error,
  children,
  className,
}: {
  label: string
  help?: ReactNode
  error?: string | null
  children: (props: { id: string; 'aria-invalid'?: boolean; 'aria-describedby'?: string }) => ReactNode
  className?: string
}) {
  const id = useId()
  const descId = `${id}-desc`
  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      <label htmlFor={id} className="text-sm font-medium text-text">
        {label}
      </label>
      {children({ id, 'aria-invalid': error ? true : undefined, 'aria-describedby': help || error ? descId : undefined })}
      {error ? (
        <p id={descId} className="flex items-center gap-1 text-xs text-crit">
          <AlertCircle className="size-3.5" aria-hidden />
          {error}
        </p>
      ) : help ? (
        <p id={descId} className="text-xs text-subtle">
          {help}
        </p>
      ) : null}
    </div>
  )
}

export function Checkbox({
  checked,
  onCheckedChange,
  label,
  description,
  disabled,
}: {
  checked: boolean
  onCheckedChange: (v: boolean) => void
  label: ReactNode
  description?: ReactNode
  disabled?: boolean
}) {
  const id = useId()
  return (
    <div className="flex items-start gap-2.5">
      <CheckboxPrimitive.Root
        id={id}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(v) => onCheckedChange(v === true)}
        className="mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-sm border border-border-strong bg-surface transition-colors duration-[120ms] data-[state=checked]:border-primary data-[state=checked]:bg-primary disabled:opacity-50 dark:bg-surface-2"
      >
        <CheckboxPrimitive.Indicator>
          <Check className="size-3 text-on-primary" strokeWidth={3} aria-hidden />
        </CheckboxPrimitive.Indicator>
      </CheckboxPrimitive.Root>
      <label htmlFor={id} className="flex flex-col">
        <span className="text-base text-text">{label}</span>
        {description ? <span className="text-xs text-subtle">{description}</span> : null}
      </label>
    </div>
  )
}
