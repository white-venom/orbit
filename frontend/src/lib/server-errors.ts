// Admin → Server errors (request 149): Orbit's own errors, grouped (app/server_errors.py, routers/server_errors.py).
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPost } from '@/lib/api'

export type ServerErrorStatus = 'open' | 'resolved'
export type ServerErrorFilter = ServerErrorStatus | 'all'

export interface ServerErrorItem {
  id: number
  source: 'request' | 'log' | string
  exc_type: string
  message: string
  location: string
  logger: string | null
  method: string | null
  path: string | null
  count: number
  first_seen: string
  last_seen: string
  status: ServerErrorStatus
  resolved_at: string | null
  resolved_by: string | null
}

export interface ServerErrorDetail extends ServerErrorItem {
  traceback: string
}

export interface ServerErrorList {
  total: number
  items: ServerErrorItem[]
  open: number
  resolved: number
  storage_bytes: number
  max_groups: number
}

export const SERVER_ERRORS_PATH = '/admin/server-errors'

export const serverErrorsApi = {
  list: (status: ServerErrorFilter, q: string) => apiGet<ServerErrorList>('/server-errors', { status, q, limit: 500 }),
  get: (id: number) => apiGet<ServerErrorDetail>(`/server-errors/${id}`),
  resolve: (id: number) => apiPost<ServerErrorItem>(`/server-errors/${id}/resolve`, {}),
  remove: (id: number) => apiDelete<void>(`/server-errors/${id}`),
  clear: (which: 'resolved' | 'all') => apiPost<{ removed: number }>('/server-errors/clear', { which }),
}

export const useServerErrors = (status: ServerErrorFilter, q: string) =>
  useQuery({
    queryKey: ['server-errors', status, q],
    queryFn: () => serverErrorsApi.list(status, q),
    refetchInterval: 30_000,
    staleTime: 10_000,
  })

/** Where it happened, in short: "GET /api/devices" for a request, the logger's name for a background error. */
export function whereText(e: Pick<ServerErrorItem, 'method' | 'path' | 'logger' | 'source'>): string {
  if (e.path) return `${e.method ?? ''} ${e.path}`.trim()
  if (e.logger) return `Background (${e.logger})`
  return e.source === 'request' ? 'A request' : 'Background'
}

/** Bytes as KB / MB for the page header. */
export function storageText(bytes: number): string {
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}
