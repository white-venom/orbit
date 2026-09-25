import * as T from '@radix-ui/react-tabs'
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

export const Tabs = T.Root
export const TabsContent = T.Content

export function TabsList({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <T.List className={cn('flex gap-1 overflow-x-auto border-b border-border', className)}>{children}</T.List>
  )
}

export function TabsTrigger({ value, children }: { value: string; children: ReactNode }) {
  return (
    <T.Trigger
      value={value}
      className="-mb-px inline-flex h-9 items-center gap-1.5 whitespace-nowrap border-b-2 border-transparent px-3 text-base text-muted transition-colors duration-[120ms] hover:text-text data-[state=active]:border-primary data-[state=active]:font-medium data-[state=active]:text-text [&_svg]:size-4"
    >
      {children}
    </T.Trigger>
  )
}
