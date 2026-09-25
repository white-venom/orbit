import { SNMP_AUTH_PROTOCOLS, SNMP_PRIV_PROTOCOLS, type SnmpV3Value } from '@/lib/snmp'
import { Field, Input, NativeSelect } from '@/components/ui/form'

const KEEP_HELP = 'Saved. Leave empty to keep it.'

/**
 * SNMPv3 user, auth and privacy fields (switches and firewalls).
 * With `saved`, empty fields keep the stored values: the protocols get a "Keep saved" choice
 * and the user and passwords say so below the field. Stored values are never shown.
 */
export function SnmpV3Fields({
  value,
  onChange,
  saved = false,
  userLabel = 'Username',
  errors = {},
}: {
  value: SnmpV3Value
  onChange: (patch: Partial<SnmpV3Value>) => void
  saved?: boolean
  userLabel?: string
  errors?: Partial<Record<'user' | 'authPass' | 'privPass', string | null>>
}) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <Field label={userLabel} error={errors.user} help={saved ? KEEP_HELP : undefined} className="sm:col-span-2">
        {(p) => <Input {...p} autoComplete="off" value={value.user} onChange={(e) => onChange({ user: e.target.value })} />}
      </Field>
      <Field label="Auth protocol">
        {(p) => (
          <NativeSelect {...p} value={value.authProto} onChange={(e) => onChange({ authProto: e.target.value as SnmpV3Value['authProto'] })}>
            {saved ? <option value="">Keep saved</option> : null}
            {SNMP_AUTH_PROTOCOLS.map((v) => (
              <option key={v} value={v}>
                {v.toUpperCase()}
              </option>
            ))}
          </NativeSelect>
        )}
      </Field>
      <Field label="Auth password" error={errors.authPass} help={saved ? KEEP_HELP : undefined}>
        {(p) => (
          <Input {...p} type="password" autoComplete="new-password" value={value.authPass} onChange={(e) => onChange({ authPass: e.target.value })} />
        )}
      </Field>
      <Field label="Privacy protocol">
        {(p) => (
          <NativeSelect {...p} value={value.privProto} onChange={(e) => onChange({ privProto: e.target.value as SnmpV3Value['privProto'] })}>
            {saved ? <option value="">Keep saved</option> : null}
            {SNMP_PRIV_PROTOCOLS.map((v) => (
              <option key={v} value={v}>
                {v.toUpperCase()}
              </option>
            ))}
          </NativeSelect>
        )}
      </Field>
      <Field label="Privacy password" error={errors.privPass} help={saved ? KEEP_HELP : undefined}>
        {(p) => (
          <Input {...p} type="password" autoComplete="new-password" value={value.privPass} onChange={(e) => onChange({ privPass: e.target.value })} />
        )}
      </Field>
    </div>
  )
}
