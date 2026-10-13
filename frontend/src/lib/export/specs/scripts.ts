// Control -> Scripts: the script library (name, shell, who it runs as, time limit, version). The bodies are optional.
import { formatTimeout, listScripts, runAsText, shellLabel, shortSha, type Script } from '@/lib/scripts'
import { custom, defineSpec, mono, num, section, text, time } from '../fields'

export const spec = defineSpec<{ items: Script[]; total: number }>({
  page: 'scripts',
  title: 'Scripts',
  load: () => listScripts(),
  sections: [
    section<{ items: Script[]; total: number }, Script>({
      key: 'scripts',
      title: 'Script library',
      rows: (d) => d.items,
      fields: [
        text('name', 'Script', (s) => s.name, { width: 'wide' }),
        text('description', 'What it does', (s) => s.description || null, { width: 'wide' }),
        text('shell', 'Shell', (s) => shellLabel[s.shell]),
        text('run_as', 'Runs as', (s) => runAsText(s)),
        text('timeout', 'Stops after', (s) => formatTimeout(s.timeout_seconds), { align: 'right', width: 'narrow' }),
        num('version', 'Version', (s) => s.version),
        custom('state', 'State', (s) => (s.is_active ? { status: 'ok', text: 'On' } : { status: 'unknown', text: 'Off' }), { width: 'narrow' }),
        mono('sha', 'SHA-256', (s) => shortSha(s.sha256), { optional: true }),
        time('updated', 'Changed', (s) => s.updated_at, { optional: true }),
        text('updated_by', 'Changed by', (s) => s.updated_by || s.created_by || null, { optional: true }),
        mono('body', 'Script text', (s) => s.body, { optional: true, width: 'wide', multiline: true }),
      ],
      empty: 'No scripts yet.',
    }),
  ],
})
