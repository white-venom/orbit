import { useState } from 'react'
import { Check, Copy, Download } from 'lucide-react'
import { SETUP_COMMAND, SETUP_SCRIPT_NAME, SETUP_SCRIPT_URL } from '@/lib/setup-this-pc'

/** Request 152: how to set up a PC that opens the dashboard (download + one admin command). */
export function SetupThisPc({ lead }: { lead: string }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(SETUP_COMMAND)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }
  return (
    <div className="flex flex-col gap-1.5 text-xs text-muted" data-testid="setup-this-pc">
      <p>{lead}</p>
      <p>
        <a href={SETUP_SCRIPT_URL} download={SETUP_SCRIPT_NAME} className="inline-flex items-center gap-1 font-medium text-link underline-offset-2 hover:underline">
          <Download className="size-3.5" aria-hidden />
          Download “Set up this PC”
        </a>
        , then open PowerShell as administrator and run:
      </p>
      <div className="flex items-start gap-1.5">
        <code className="min-w-0 flex-1 break-all rounded bg-surface-2 px-1.5 py-1 font-mono text-[11px] text-text">{SETUP_COMMAND}</code>
        <button
          type="button"
          onClick={() => void copy()}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-1 text-text hover:bg-surface-2"
          aria-label="Copy the command"
        >
          {copied ? <Check className="size-3.5" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <p>Once per PC. It adds the Orbit names and trusts the Orbit certificate; nothing else is installed.</p>
    </div>
  )
}
