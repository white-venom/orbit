import { useCallback, useEffect, useSyncExternalStore } from 'react'

export type Theme = 'light' | 'dark'
const KEY = 'orbit-theme'

// One shared store, so every useTheme() (top bar toggle, Settings page) sees the same value.
const listeners = new Set<() => void>()

function current(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
}

function apply(t: Theme) {
  document.documentElement.dataset.theme = t
  listeners.forEach((fn) => fn())
}

function subscribe(fn: () => void) {
  listeners.add(fn)
  return () => {
    listeners.delete(fn)
  }
}

export function useTheme() {
  const theme = useSyncExternalStore(subscribe, current, current)

  const setTheme = useCallback((t: Theme) => {
    try {
      localStorage.setItem(KEY, t)
    } catch {
      // storage can be unavailable (private mode); theme still applies for this visit
    }
    apply(t)
  }, [])

  // Follow the OS while the user hasn't picked a theme explicitly.
  useEffect(() => {
    const mq = matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      let saved: string | null
      try {
        saved = localStorage.getItem(KEY)
      } catch {
        saved = null
      }
      if (!saved) apply(mq.matches ? 'dark' : 'light')
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  return { theme, setTheme, toggle: () => setTheme(theme === 'dark' ? 'light' : 'dark') }
}
