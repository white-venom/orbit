import { createContext, useCallback, useContext, useState, type ReactNode } from 'react'
import { CheckCircle2, X, XCircle } from 'lucide-react'
import { cn } from '@/lib/utils'

interface ToastItem {
  id: number
  kind: 'success' | 'error'
  message: string
}

const ToastCtx = createContext<{ push: (kind: ToastItem['kind'], message: string) => void } | null>(null)

let seq = 0

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const dismiss = useCallback((id: number) => setItems((xs) => xs.filter((x) => x.id !== id)), [])
  const push = useCallback(
    (kind: ToastItem['kind'], message: string) => {
      const id = ++seq
      setItems((xs) => [...xs.slice(-3), { id, kind, message }])
      if (kind === 'success') setTimeout(() => dismiss(id), 4000)
    },
    [dismiss],
  )
  return (
    <ToastCtx.Provider value={{ push }}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(360px,calc(100vw-32px))] flex-col gap-2">
        {items.map((t) => (
          <div
            key={t.id}
            role={t.kind === 'error' ? 'alert' : 'status'}
            className={cn(
              'pointer-events-auto flex items-start gap-2 rounded-lg border bg-surface px-3 py-2.5 text-base shadow-pop',
              t.kind === 'error' ? 'border-crit-dot' : 'border-border',
            )}
          >
            {t.kind === 'error' ? (
              <XCircle className="mt-0.5 size-4 shrink-0 text-crit" aria-hidden />
            ) : (
              <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
            )}
            <span className="flex-1">{t.message}</span>
            <button aria-label="Dismiss" onClick={() => dismiss(t.id)} className="text-subtle hover:text-text">
              <X className="size-4" />
            </button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

export function useToast() {
  const ctx = useContext(ToastCtx)
  if (!ctx) throw new Error('useToast must be used inside ToastProvider')
  return {
    success: (m: string) => ctx.push('success', m),
    error: (m: string) => ctx.push('error', m),
  }
}
