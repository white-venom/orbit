// The public "Install Orbit on this PC" page (/get, no sign-in). IT shares its address with the install code in the
// fragment (/get#code=K7P-4QX-M2): a fragment never reaches a server or a log. Everything here is static text plus
// /api/setup/download-info; Orbit Setup.exe itself holds no secrets.
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  Ban,
  Check,
  ChevronDown,
  Copy,
  Download,
  Eye,
  KeyRound,
  ShieldAlert,
  ShieldCheck,
  Usb,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import { formatSize } from '@/lib/agent-updates'
import { copyText } from '@/lib/install-agent'
import { CONSENT_SUMMARY, codeFromHash, SETUP_EXE_URL, setupApi } from '@/lib/setup'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/feedback'
import { GetSky } from './get-sky'
import './get-page.css'

function OrbitMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden>
      <rect width="32" height="32" rx="7" className="fill-primary" />
      <circle cx="16" cy="16" r="5" className="fill-white" />
      <ellipse cx="16" cy="16" rx="11" ry="5.5" fill="none" className="stroke-white" strokeWidth="1.8" transform="rotate(-30 16 16)" />
    </svg>
  )
}

function useHashCode(): string | null {
  const [code, setCode] = useState(() => codeFromHash(window.location.hash))
  useEffect(() => {
    const onHash = () => setCode(codeFromHash(window.location.hash))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  return code
}

// ---- the install code -------------------------------------------------------------------------------------------

function CodeCard({ code }: { code: string | null }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const box = useRef<HTMLDivElement>(null)
  const copy = async () => {
    if (!code) return
    const ok = await copyText(code, box.current)
    setState(ok ? 'copied' : 'failed')
    if (ok) setTimeout(() => setState('idle'), 2000)
  }
  return (
    <div ref={box} className="get-glass flex w-full flex-col gap-3 rounded-lg border border-border bg-surface p-5 md:w-80">
      <div className="flex items-center gap-2 text-muted">
        <KeyRound className="size-4" aria-hidden />
        <h2 className="text-xs font-medium uppercase tracking-[0.04em]">Your install code</h2>
      </div>
      {code ? (
        <>
          <p data-testid="install-code" className="font-mono text-2xl font-semibold tracking-[0.12em] text-text">
            {code}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" icon={state === 'copied' ? <Check /> : <Copy />} onClick={() => void copy()} aria-label="Copy the install code">
              {state === 'copied' ? 'Copied' : 'Copy'}
            </Button>
            <span aria-live="polite" className="text-xs text-subtle">
              {state === 'failed' ? 'Could not copy. Type it in by hand.' : 'Orbit Setup asks for it.'}
            </span>
          </div>
          <p className="text-xs text-subtle">It works for a limited time and a limited number of PCs.</p>
        </>
      ) : (
        <p className="text-sm text-muted">
          No code in this link. Ask IT for an install code. It looks like{' '}
          <span className="whitespace-nowrap font-mono font-medium text-text">K7P-4QX-M2</span>.
        </p>
      )}
    </div>
  )
}

// ---- the download button ------------------------------------------------------------------------------------------

function DownloadArea() {
  const info = useQuery({ queryKey: ['setup-download-info'], queryFn: setupApi.downloadInfo, staleTime: 60_000, retry: 1 })
  const missing = info.data && !info.data.available
  const meta = info.data?.available
    ? [info.data.filename, info.data.size_bytes ? formatSize(info.data.size_bytes) : null, info.data.version ? `version ${info.data.version}` : null]
        .filter(Boolean)
        .join(' · ')
    : null
  const big = 'h-12 px-6 text-md [&_svg]:size-5'
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {missing ? (
          <Button variant="primary" disabled icon={<Download />} className={big}>
            Download Orbit Setup
          </Button>
        ) : (
          <a
            href={SETUP_EXE_URL}
            className={cn(
              'get-cta inline-flex items-center justify-center gap-2 rounded-md bg-primary font-medium text-on-primary transition-colors duration-[120ms] ease-out hover:bg-primary-hover',
              big,
            )}
          >
            <Download aria-hidden />
            Download Orbit Setup
          </a>
        )}
        {info.isLoading ? <Skeleton className="h-4 w-48" /> : meta ? <span className="text-sm text-subtle">{meta}</span> : null}
      </div>
      {missing ? (
        <div role="status" className="flex items-start gap-2 rounded-md border border-border bg-warn-soft px-3 py-2 text-sm text-text">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden />
          <span>
            <span className="font-semibold text-warn">Orbit Setup is not on this server yet.</span> Ask IT to add it, then
            open this page again.
          </span>
        </div>
      ) : null}
      {info.isError ? (
        <p className="text-sm text-muted">
          Could not check the download. If it doesn't start, this PC may not be on the office network: ask IT.
        </p>
      ) : null}
    </div>
  )
}

// ---- the four steps -----------------------------------------------------------------------------------------------

/** A small drawing of what the person sees in that step (decorative; the text says it all). */
function Window({ title, children, tone = 'plain' }: { title: string; children: ReactNode; tone?: 'plain' | 'info' }) {
  return (
    <div aria-hidden className="overflow-hidden rounded-md border border-border-strong bg-surface text-xs shadow-pop">
      <div className={cn('px-2.5 py-1.5 font-medium', tone === 'info' ? 'bg-primary text-on-primary' : 'bg-surface-2 text-text')}>
        {title}
      </div>
      <div className="flex flex-col gap-2 px-2.5 py-2 text-muted">{children}</div>
    </div>
  )
}

function Mark({ children }: { children: ReactNode }) {
  return <span className="rounded-sm ring-2 ring-ring ring-offset-1 ring-offset-surface">{children}</span>
}

function Step({
  n,
  icon: Icon,
  title,
  children,
  picture,
}: {
  n: number
  icon: LucideIcon
  title: string
  children: ReactNode
  picture: ReactNode
}) {
  return (
    <li className="get-glass flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
      <div className="flex items-center gap-2.5">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-info-soft text-info">
          <Icon className="size-4" aria-hidden />
        </span>
        <span className="text-xs font-medium uppercase tracking-[0.04em] text-subtle">Step {n}</span>
      </div>
      <h3 className="text-md font-semibold leading-snug text-text">{title}</h3>
      <div className="flex flex-col gap-2 text-sm text-muted">{children}</div>
      <div className="mt-auto pt-1">{picture}</div>
    </li>
  )
}

function Steps({ code }: { code: string | null }) {
  return (
    <ol className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <Step
        n={1}
        icon={Download}
        title="Download Orbit Setup"
        picture={
          <Window title="Downloads">
            <span className="flex items-center gap-2 text-text">
              <Download className="size-3.5 text-primary" />
              Orbit Setup.exe
            </span>
          </Window>
        }
      >
        <p>Click the Download button above, then open the file from the browser's downloads.</p>
      </Step>
      <Step
        n={2}
        icon={ShieldAlert}
        title="“Windows protected your PC”"
        picture={
          <Window title="Windows protected your PC" tone="info">
            <span>An unrecognised app was stopped from starting.</span>
            <span className="text-link underline">
              <Mark>More info</Mark>
            </span>
            <span className="flex justify-end">
              <Mark>
                <span className="inline-block rounded-sm border border-border-strong bg-surface-2 px-2 py-0.5 text-text">Run anyway</span>
              </Mark>
            </span>
          </Window>
        }
      >
        <p>
          If Windows shows this, click <strong className="font-medium text-text">More info</strong>, then{' '}
          <strong className="font-medium text-text">Run anyway</strong>.
        </p>
      </Step>
      <Step
        n={3}
        icon={ShieldCheck}
        title="Click Yes on the admin prompt"
        picture={
          <Window title="User Account Control">
            <span>Do you want to allow this app to make changes to your device?</span>
            <span className="flex justify-end gap-2">
              <Mark>
                <span className="inline-block rounded-sm bg-primary px-2.5 py-0.5 text-on-primary">Yes</span>
              </Mark>
              <span className="inline-block rounded-sm border border-border-strong px-2.5 py-0.5 text-text">No</span>
            </span>
          </Window>
        }
      >
        <p>Windows asks for permission. If it asks for a password, ask IT: installing needs a Windows administrator.</p>
      </Step>
      <Step
        n={4}
        icon={KeyRound}
        title="Type the code and the PC's details"
        picture={
          <Window title="Orbit Setup">
            <span>Install code</span>
            <span className="rounded-sm border border-border-strong bg-surface-2 px-2 py-1 font-mono text-text">{code ?? 'K7P-4QX-M2'}</span>
            <span>Name · Branch · Room</span>
          </Window>
        }
      >
        <p>
          Type the install code, give the PC a name, pick its branch and room, read what IT can do, and agree. Setup does the
          rest in about 3 minutes.
        </p>
      </Step>
    </ol>
  )
}

// ---- questions ------------------------------------------------------------------------------------------------------

function Question({ icon: Icon, title, children }: { icon: LucideIcon; title: string; children: ReactNode }) {
  return (
    <details className="group border-b border-border last:border-b-0">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-3.5 text-base font-medium text-text hover:bg-surface-2 [&::-webkit-details-marker]:hidden">
        <Icon className="size-4 shrink-0 text-muted" aria-hidden />
        <span className="flex-1">{title}</span>
        <ChevronDown className="size-4 shrink-0 text-subtle transition-transform duration-[120ms] group-open:rotate-180" aria-hidden />
      </summary>
      <div className="flex flex-col gap-3 px-4 pb-4 pl-11 text-sm text-muted">{children}</div>
    </details>
  )
}

const CONSENT_ICONS: LucideIcon[] = [Wrench, Eye, Ban]

function Questions() {
  return (
    <div className="get-glass rounded-lg border border-border bg-surface">
      <Question icon={ShieldAlert} title="Why does Windows warn about Orbit Setup?">
        <p>
          Orbit Setup comes from your IT team and isn't signed with a paid certificate, so Windows doesn't recognise it
          yet. It is safe to run: it works only on the office network, only with an install code from IT, and it installs
          only Orbit.
        </p>
      </Question>
      <Question icon={Eye} title="What can IT see and do on this PC?">
        <p>Before anything is installed, Orbit Setup shows this list, and the PC's user agrees once:</p>
        <div className="grid gap-4 md:grid-cols-3">
          {CONSENT_SUMMARY.map((s, i) => {
            const Icon = CONSENT_ICONS[i] ?? Check
            return (
              <div key={s.title} className="flex flex-col gap-2">
                <h3 className="flex items-center gap-1.5 text-sm font-semibold text-text">
                  <Icon className="size-4 text-muted" aria-hidden />
                  {s.title}
                </h3>
                <ul className="flex flex-col gap-1.5">
                  {s.items.map((item) => (
                    <li key={item} className="flex gap-2">
                      <span aria-hidden className="mt-2 size-1 shrink-0 rounded-full bg-subtle" />
                      <span>{item}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )
          })}
        </div>
      </Question>
      <Question icon={Usb} title="Installing on many PCs? Use a pendrive">
        <p>
          Copy Orbit Setup.exe to a pendrive once, then run it from the pendrive on each PC. Windows usually doesn't warn
          about files from a pendrive. Each PC still needs the office network and an install code.
        </p>
      </Question>
    </div>
  )
}

// ---- the page -----------------------------------------------------------------------------------------------------

export function GetAgentPage() {
  const code = useHashCode()
  useEffect(() => {
    const before = document.title
    document.title = 'Install Orbit on this PC'
    return () => {
      document.title = before
    }
  }, [])

  return (
    <div className="get-page flex min-h-full flex-col bg-bg text-text">
      <GetSky />
      <header className="get-glass border-b border-border bg-surface">
        <div className="mx-auto flex max-w-5xl items-center gap-2.5 px-4 py-3 sm:px-6">
          <OrbitMark className="size-7" />
          <div className="leading-tight">
            <div className="text-base font-semibold">Orbit</div>
            <div className="text-xs text-subtle">Office network dashboard</div>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-10 px-4 py-8 sm:px-6 sm:py-12">
        <section aria-labelledby="get-title" className="flex flex-col gap-6 md:flex-row md:items-center md:justify-between md:gap-10">
          <div className="flex max-w-[60ch] flex-col gap-5">
            <div className="flex flex-col gap-2">
              <p className="text-sm font-medium text-link">Orbit Setup</p>
              <h1 id="get-title" className="get-title text-2xl font-semibold tracking-[-0.01em]">
                Install Orbit on this PC
              </h1>
              <p className="text-md text-muted">
                Orbit lets your IT team look after this PC: help you remotely, keep Windows and software up to date, and
                spot problems early. It takes about 3 minutes.
              </p>
            </div>
            <DownloadArea />
          </div>
          <CodeCard code={code} />
        </section>

        <section aria-labelledby="get-steps" className="flex flex-col gap-4">
          <h2 id="get-steps" className="text-lg font-semibold">
            Four steps
          </h2>
          <Steps code={code} />
        </section>

        <section aria-labelledby="get-questions" className="flex flex-col gap-4">
          <h2 id="get-questions" className="text-lg font-semibold">
            Questions
          </h2>
          <Questions />
        </section>
      </main>

      <footer className="get-glass border-t border-border bg-surface">
        <p className="mx-auto max-w-5xl px-4 py-4 text-xs text-subtle sm:px-6">
          Orbit works only on the office network. Something not working? Ask your IT team.
        </p>
      </footer>
    </div>
  )
}
