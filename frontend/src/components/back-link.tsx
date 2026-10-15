import { ArrowLeft } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router-dom'

// "Back" on a detail page: returns to the page the user came from (with its filters, page and scroll, which the
// list pages keep in the URL), or to `fallback` when the page was opened directly (new tab, pasted link).
export function BackLink({ fallback, fallbackLabel }: { fallback: string; fallbackLabel: string }) {
  const navigate = useNavigate()
  const location = useLocation()
  // React Router gives the first entry of a browser tab the key "default": there is no in-app page to go back to.
  const canGoBack = location.key !== 'default'
  return (
    <button
      type="button"
      onClick={() => (canGoBack ? navigate(-1) : navigate(fallback))}
      className="mb-3 inline-flex items-center gap-1 text-sm text-muted hover:text-text"
    >
      <ArrowLeft className="size-4" aria-hidden /> {canGoBack ? 'Back' : fallbackLabel}
    </button>
  )
}
