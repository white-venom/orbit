import { createContext, useCallback, useContext, useEffect, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, setPasswordChangeHandler, setUnauthorizedHandler } from './api'
import type { Permission, User } from './types'

interface AuthState {
  user: User | null
  loading: boolean
  can: (p: Permission) => boolean
  isSuperAdmin: boolean
  refresh: () => Promise<void>
  logout: () => Promise<void>
}

const AuthCtx = createContext<AuthState | null>(null)

/** Pages that work without signing in (the PC being set up opens /get): no /api/auth/me call there, which only
 *  answered 401 and logged an error in the browser console (QA 2026-10-04). */
function isPublicPath(pathname: string): boolean {
  return pathname === '/get' || pathname === '/get/'
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const me = useQuery({
    enabled: !isPublicPath(window.location.pathname),
    queryKey: ['me'],
    queryFn: async () => {
      try {
        return await api.me()
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null
        throw e
      }
    },
    staleTime: 60_000,
    retry: false,
  })

  const clear = useCallback(() => {
    qc.setQueryData(['me'], null)
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'me' })
  }, [qc])

  useEffect(() => setUnauthorizedHandler(clear), [clear])
  useEffect(
    () =>
      setPasswordChangeHandler(() => {
        void qc.invalidateQueries({ queryKey: ['me'] })
      }),
    [qc],
  )

  const user = me.data ?? null
  const isSuperAdmin = user?.role === 'super_admin'
  const value: AuthState = {
    user,
    loading: me.isLoading,
    isSuperAdmin,
    can: (p) => !!user && (isSuperAdmin || user.permissions.includes(p)),
    refresh: async () => {
      await qc.invalidateQueries({ queryKey: ['me'] })
    },
    logout: async () => {
      try {
        await api.logout()
      } finally {
        clear()
      }
    },
  }
  return <AuthCtx.Provider value={value}>{children}</AuthCtx.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthCtx)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}
