import { useCallback, useEffect, useState } from 'react'

export type Theme = 'light' | 'dark'
const KEY = 'orbit-theme'

function current(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
}

export function useTheme() {
  const [theme, setThemeState] = useState<Theme>(current)

  const setTheme = useCallback((t: Theme) => {
    document.documentElement.dataset.theme = t
    try {
      localStorage.setItem(KEY, t)
    } catch {
      // storage can be unavailable (private mode); theme still applies for this visit
    }
    setThemeState(t)
  }, [])

  // Follow the OS while the user hasn't picked a theme explicitly.
  useEffect(() => {
    let saved: string | null
    try {
      saved = localStorage.getItem(KEY)
    } catch {
      saved = null
    }
    if (saved) return
    const mq = matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      const t: Theme = mq.matches ? 'dark' : 'light'
      document.documentElement.dataset.theme = t
      setThemeState(t)
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  return { theme, setTheme, toggle: () => setTheme(theme === 'dark' ? 'light' : 'dark') }
}
