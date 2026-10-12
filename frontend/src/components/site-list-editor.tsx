// A list editor for website patterns (the Websites restriction): one site per line, checked as you type with the same
// rule as the server and the agent (lib/restrictions.ts siteProblem). Used in the profile editor, the per-PC exception
// and the never-block list.
import { Field } from '@/components/ui/form'
import { parseSiteText, siteListError } from '@/lib/restrictions'

const textareaCls =
  'min-h-24 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-sm text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

export function SiteListEditor({
  label,
  text,
  onChange,
  max,
  help,
  placeholder = 'youtube.com\nfacebook.com\nhttps://example.com/page',
  className,
}: {
  label: string
  text: string
  onChange: (text: string) => void
  max: number
  help?: string
  placeholder?: string
  className?: string
}) {
  const count = parseSiteText(text).length
  const problem = siteListError(text) ?? (count > max ? `At most ${max} sites here (this has ${count})` : null)
  return (
    <Field
      label={label}
      className={className}
      error={problem}
      help={`${help ? `${help} ` : ''}One site per line; site.com covers its subdomains. ${count} of ${max} sites.`}
    >
      {(p) => (
        <textarea
          {...p}
          className={textareaCls}
          rows={5}
          spellCheck={false}
          value={text}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </Field>
  )
}
