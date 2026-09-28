import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { Check, Columns3, RotateCcw, Rows3 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { ColumnEntry } from '@/lib/device-columns'

const item =
  'group flex h-7 cursor-pointer select-none items-center gap-2 rounded-sm px-2 text-sm text-text outline-none data-[disabled]:cursor-default data-[highlighted]:bg-surface-2 data-[disabled]:text-muted'

function Box() {
  return (
    <span
      aria-hidden
      className="flex size-4 shrink-0 items-center justify-center rounded-sm border border-border-strong bg-surface group-data-[state=checked]:border-primary group-data-[state=checked]:bg-primary dark:bg-surface-2"
    >
      <Dropdown.ItemIndicator>
        <Check className="size-3 text-on-primary" strokeWidth={3} />
      </Dropdown.ItemIndicator>
    </span>
  )
}

/**
 * "Columns" menu for a table: a checkbox per column of the table's registry (the menu stays open while
 * ticking), plus "Show all" and "Reset to default". `always` columns are listed as ticked and disabled.
 */
export function ColumnChooser({
  columns,
  visible,
  onChange,
  onShowAll,
  onReset,
  isDefault,
}: {
  columns: readonly ColumnEntry[]
  /** Keys of the shown optional columns. */
  visible: readonly string[]
  onChange: (key: string, on: boolean) => void
  onShowAll: () => void
  onReset: () => void
  isDefault: boolean
}) {
  const always = columns.filter((c) => c.always)
  const optional = columns.filter((c) => !c.always)
  const shown = always.length + optional.filter((c) => visible.includes(c.key)).length
  return (
    // Not modal: the table stays visible and readable (not hidden from screen readers) while columns are ticked.
    <Dropdown.Root modal={false}>
      <Dropdown.Trigger asChild>
        <Button size="sm" variant="secondary" icon={<Columns3 />} aria-label={`Columns: ${shown} of ${columns.length} shown`}>
          Columns
          <span className="font-normal tabular-nums text-muted" aria-hidden>
            {shown}/{columns.length}
          </span>
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Portal>
        <Dropdown.Content
          align="end"
          sideOffset={6}
          collisionPadding={16}
          // Scrolls only on short screens; tabIndex 0 keeps that scroll box reachable by keyboard (arrows move too).
          tabIndex={0}
          className="z-50 max-h-[var(--radix-dropdown-menu-content-available-height)] w-60 max-w-[calc(100vw-32px)] overflow-y-auto rounded-md border border-border bg-surface p-1 shadow-pop"
        >
          <Dropdown.Label className="px-2 pb-1 pt-1.5 text-xs font-medium text-muted">Show columns</Dropdown.Label>
          {always.map((c) => (
            <Dropdown.CheckboxItem key={c.key} checked disabled className={item}>
              <Box />
              {c.label}
              <span className="ml-auto text-xs text-subtle">always</span>
            </Dropdown.CheckboxItem>
          ))}
          {optional.map((c) => (
            <Dropdown.CheckboxItem
              key={c.key}
              checked={visible.includes(c.key)}
              onCheckedChange={(on) => onChange(c.key, on)}
              // Keep the menu open, so several columns can be picked in one go.
              onSelect={(e) => e.preventDefault()}
              className={item}
            >
              <Box />
              {c.label}
            </Dropdown.CheckboxItem>
          ))}
          <Dropdown.Separator className="my-1 h-px bg-border" />
          <Dropdown.Item
            disabled={shown === columns.length}
            onSelect={(e) => {
              e.preventDefault()
              onShowAll()
            }}
            className={item}
          >
            <Rows3 className="size-4 text-subtle" aria-hidden /> Show all
          </Dropdown.Item>
          <Dropdown.Item
            disabled={isDefault}
            onSelect={(e) => {
              e.preventDefault()
              onReset()
            }}
            className={item}
          >
            <RotateCcw className="size-4 text-subtle" aria-hidden /> Reset to default
          </Dropdown.Item>
        </Dropdown.Content>
      </Dropdown.Portal>
    </Dropdown.Root>
  )
}
