import * as T from '@radix-ui/react-tabs'
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

export const Tabs = T.Root
export const TabsContent = T.Content

export function TabsList({ children, className }: { children: ReactNode; className?: string }) {
  return (
    // Scrolls sideways only when the tabs don't fit; never vertically (the active underline
    // overlaps the border by 1px, which used to create a tiny vertical scrollbar).
    <T.List
      className={cn(
        'relative flex gap-1 overflow-x-auto overflow-y-hidden border-b border-border [scrollbar-width:none] [&::-webkit-scrollbar]:hidden',
        className,
      )}
    >
      {children}
    </T.List>
  )
}

export function TabsTrigger({ value, children }: { value: string; children: ReactNode }) {
  return (
    <T.Trigger
      value={value}
      // The active underline is an inset shadow, so it doesn't stick out of the tab bar.
      className="inline-flex h-9 shrink-0 items-center max-sm:h-11 gap-1.5 whitespace-nowrap px-3 text-base text-muted transition-colors duration-[120ms] hover:text-text data-[state=active]:font-medium data-[state=active]:text-text data-[state=active]:shadow-[inset_0_-2px_0_var(--primary)] [&_svg]:size-4"
    >
      {children}
    </T.Trigger>
  )
}
