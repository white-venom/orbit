import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Link2 } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { hidePasswords } from '@/lib/hide-passwords'
import {
  BRAND_LABEL,
  DEFAULT_API_PORT,
  DEFAULT_PRIV,
  effectiveSnmp,
  firewallBody,
  initialForm,
  initialWanRows,
  ipChanged,
  mgmtIpHint,
  PRIV_HELP,
  savedAfterEdit,
  validateFirewallForm,
  wanLineChanges,
  wanPortError,
  type FirewallForm,
  type WanRow,
} from '@/lib/firewall'
import { LINE_KIND_LABEL } from '@/lib/lines'
import type { Branch, Firewall, FirewallBrand } from '@/lib/types'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { useToast } from '@/components/ui/toast'
import { SnmpV3Fields } from '@/components/snmp-fields'

const KEEP = 'Saved. Leave empty to keep it.'

function Section({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <fieldset className="flex min-w-0 flex-col gap-3 rounded-md border border-border p-3">
      <legend className="px-1 text-sm font-medium text-text">{title}</legend>
      <p className="text-xs text-subtle">{description}</p>
      {children}
    </fieldset>
  )
}

/**
 * Add or edit a firewall's monitoring settings: address, branch, SNMPv3, the read-only API login and
 * which lines plug into which WAN port. Secrets are write-only: the server never returns them.
 */
export function FirewallDialog({
  firewall,
  firewalls,
  branches,
  onClose,
  initialIp,
}: {
  firewall: Firewall | null
  firewalls: Firewall[]
  branches: Branch[]
  onClose: () => void
  /** New firewall only: pre-fills the management IP (from "Add as router" on Network devices). */
  initialIp?: string
}) {
  const fw = firewall
  const { user, can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const allowNoBranch = user?.role === 'super_admin' || !!user?.scope.all
  const canLines = can('lines.view')
  const lines = useQuery({ queryKey: ['lines'], queryFn: api.lines, enabled: canLines })

  const [form, setForm] = useState<FirewallForm>(() => (fw || !initialIp ? initialForm(fw) : { ...initialForm(fw), mgmtIp: initialIp }))
  const [rows, setRows] = useState<WanRow[] | null>(null)
  const [pick, setPick] = useState('')
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)

  const set = (patch: Partial<FirewallForm>) => setForm((f) => ({ ...f, ...patch }))
  const lineItems = lines.data?.items ?? []
  const wanRows = rows ?? initialWanRows(lineItems, fw?.id ?? null)
  const saved = savedAfterEdit(form, fw)
  const moved = ipChanged(form, fw) && !!fw && (fw.snmp_saved || fw.api_saved)
  const errors = touched ? validateFirewallForm(form, fw, { branchRequired: !allowNoBranch }) : {}
  const rowErrors = touched ? wanRows.map((r) => wanPortError(r.port)) : []
  const sophos = form.brand === 'sophos'
  const defaultPort = DEFAULT_API_PORT[form.brand]
  const certUrl = `https://${form.mgmtIp.trim() || '<firewall IP>'}${sophos ? ':4444' : ''}`

  const m = useMutation({
    mutationFn: async () => {
      const body = firewallBody(form, fw)
      const result = fw
        ? Object.keys(body).length > 0
          ? await api.updateFirewall(fw.id, body)
          : fw
        : await api.createFirewall(body)
      const failures: string[] = []
      if (lines.data) {
        for (const c of wanLineChanges(wanRows, lines.data.items, result.id)) {
          try {
            await api.updateLine(c.id, c.body)
          } catch (e) {
            failures.push(`${c.name}: ${e instanceof Error ? e.message : 'failed'}`)
          }
        }
      }
      return { result, failures }
    },
    onSuccess: ({ result, failures }) => {
      toast.success(fw ? `${result.name} saved` : `${result.name} added`)
      if (failures.length) toast.error(`The firewall was saved, but some WAN ports were not: ${failures.join('; ')}`)
      void qc.invalidateQueries({ queryKey: ['firewalls'] })
      void qc.invalidateQueries({ queryKey: ['lines'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
      onClose()
    },
    onError: (e) => setServerError(e instanceof Error ? e.message : 'Could not save the firewall'),
  })

  function submit() {
    setTouched(true)
    setServerError(null)
    hidePasswords() // the Save button sits in the footer, outside the form
    const e = validateFirewallForm(form, fw, { branchRequired: !allowNoBranch })
    if (Object.keys(e).length > 0 || wanRows.some((r) => wanPortError(r.port))) return
    m.mutate()
  }

  function changeBrand(brand: FirewallBrand) {
    // A new firewall's SNMP privacy default follows the prep guide for that brand.
    setForm((f) => ({ ...f, brand, snmp: f.snmp.privProto === DEFAULT_PRIV[f.brand] ? { ...f.snmp, privProto: DEFAULT_PRIV[brand] } : f.snmp }))
  }

  const lineById = (id: number) => lineItems.find((l) => l.id === id)
  const unlinked = lineItems.filter((l) => !wanRows.some((r) => r.lineId === l.id))
  const fwName = (id: number | null) => firewalls.find((x) => x.id === id)?.name

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={fw ? `Edit ${fw.name}` : 'Add firewall'}
      description="Read-only monitoring settings. Nothing is changed on the firewall itself."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            {fw ? 'Save changes' : 'Add firewall'}
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Name" error={errors.name} help="As in Zabbix, e.g. HO-FGT-01">
            {(p) => <Input {...p} value={form.name} onChange={(e) => set({ name: e.target.value })} autoFocus={!fw} />}
          </Field>
          <Field label="Brand" help={fw ? 'The brand cannot be changed. Remove and add the firewall again.' : undefined}>
            {(p) => (
              <NativeSelect {...p} value={form.brand} disabled={!!fw} onChange={(e) => changeBrand(e.target.value as FirewallBrand)}>
                {(Object.keys(BRAND_LABEL) as FirewallBrand[]).map((b) => (
                  <option key={b} value={b}>
                    {BRAND_LABEL[b]}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Model" help="Optional, e.g. 40F or XGS 2100. Test connection can fill it in.">
            {(p) => <Input {...p} value={form.model} onChange={(e) => set({ model: e.target.value })} />}
          </Field>
          <Field label="Management IP" error={errors.mgmtIp} help={mgmtIpHint(form.mgmtIp) ?? 'The LAN address Orbit and Zabbix reach, e.g. 192.168.5.1'}>
            {(p) => (
              <Input {...p} className="font-mono" inputMode="decimal" value={form.mgmtIp} onChange={(e) => set({ mgmtIp: e.target.value })} placeholder="192.168.5.1" />
            )}
          </Field>
          <Field label="Branch" error={errors.branchId} className="sm:col-span-2">
            {(p) => (
              <NativeSelect {...p} value={form.branchId} onChange={(e) => set({ branchId: e.target.value })}>
                <option value="" disabled={!allowNoBranch}>
                  {allowNoBranch ? 'No branch' : 'Choose a branch…'}
                </option>
                {branches.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        </div>

        {moved ? (
          <p role="alert" className="flex items-start gap-2 rounded-md bg-warn-soft px-3 py-2 text-sm text-warn">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            The management IP changed. Saved SNMP settings and the API login are deleted unless you enter them again below.
          </p>
        ) : null}

        <Section
          title="SNMPv3 (read-only)"
          description="Needed for the stats. Use the same user and settings as on the firewall: Orbit adds the firewall to Zabbix with them, and keeps them encrypted."
        >
          {fw?.snmp_saved && saved.snmp ? (
            <Checkbox checked={form.clearSnmp} onCheckedChange={(v) => set({ clearSnmp: v })} label="Delete the saved SNMP settings" />
          ) : null}
          {!form.clearSnmp ? (
            <SnmpV3Fields
              value={effectiveSnmp(form, fw)}
              onChange={(patch) => set({ snmp: { ...effectiveSnmp(form, fw), ...patch } })}
              saved={saved.snmp}
              userLabel="SNMPv3 username"
              privHelp={PRIV_HELP[form.brand]}
              errors={{ user: errors.snmpUser, authPass: errors.snmpAuthPass, privPass: errors.snmpPrivPass }}
            />
          ) : null}
        </Section>

        <Section
          title="API access (read-only, optional)"
          description="Test connection uses it to read the model and firmware. It is stored encrypted and never shown again."
        >
          {fw?.api_saved && saved.api ? (
            <Checkbox checked={form.clearApi} onCheckedChange={(v) => set({ clearApi: v })} label="Delete the saved API login" />
          ) : null}
          {!form.clearApi ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {sophos ? (
                <Field label="API username" error={errors.apiUsername} help={saved.api ? KEEP : 'The read-only API admin, e.g. orbit-ro'}>
                  {(p) => <Input {...p} autoComplete="off" value={form.apiUsername} onChange={(e) => set({ apiUsername: e.target.value })} />}
                </Field>
              ) : null}
              <Field
                label={sophos ? 'API password' : 'API token'}
                error={errors.apiSecret}
                help={
                  saved.api
                    ? KEEP
                    : sophos
                      ? "The API admin's password"
                      : 'The key from "execute api-user generate-key orbit-ro". The firewall shows it only once.'
                }
              >
                {(p) => (
                  // Always starts empty: the saved token is never sent back, so the eye shows only what is typed.
                  <PasswordInput {...p} kind="secret" autoComplete="new-password" value={form.apiSecret} onChange={(e) => set({ apiSecret: e.target.value })} />
                )}
              </Field>
              <Field
                label="API port"
                error={errors.apiPort}
                help={saved.api ? `Leave empty to keep the saved port (default ${defaultPort}).` : `Leave empty for ${defaultPort}, the ${BRAND_LABEL[form.brand]} default.`}
              >
                {(p) => (
                  <Input {...p} inputMode="numeric" className="font-mono" value={form.apiPort} onChange={(e) => set({ apiPort: e.target.value })} placeholder={saved.api ? undefined : String(defaultPort)} />
                )}
              </Field>
              <Field
                label="Certificate SHA-256 (optional)"
                error={errors.apiCert}
                className="sm:col-span-2"
                help={`${saved.api ? 'Leave empty to keep what is saved. ' : ''}For the self-signed certificate: open ${certUrl} from a LAN PC, view the certificate and copy its SHA-256 fingerprint (colons are fine). Not needed with a certificate from your own CA.`}
              >
                {(p) => (
                  <Input {...p} className="font-mono" autoComplete="off" spellCheck={false} value={form.apiCert} onChange={(e) => set({ apiCert: e.target.value })} />
                )}
              </Field>
            </div>
          ) : null}
        </Section>

        <Section
          title="WAN ports"
          description="Link each internet line to the firewall interface it is plugged into. Use the interface name Zabbix shows (e.g. wan1, Port2). The line then takes its traffic from that port."
        >
          {!canLines ? (
            <p className="text-sm text-muted">You need the right to view internet lines to link them here.</p>
          ) : lines.isError ? (
            <p className="text-sm text-crit">Could not load the lines.</p>
          ) : !lines.data ? (
            <p className="text-sm text-subtle">Loading lines…</p>
          ) : (
            <>
              {lineItems.length === 0 ? (
                <p className="text-sm text-muted">No internet lines added yet. Add them on the Lines page, then link them here.</p>
              ) : wanRows.length === 0 ? (
                <p className="text-sm text-muted">No lines linked yet.</p>
              ) : null}
              {wanRows.map((r, i) => {
                const l = lineById(r.lineId)
                if (!l) return null
                return (
                  <div key={r.lineId} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2">
                    <Field label={`${l.name} port`} error={rowErrors[i]} help={`${LINE_KIND_LABEL[l.kind]}${l.isp ? ` · ${l.isp}` : ''}`}>
                      {(p) => (
                        <Input
                          {...p}
                          className="font-mono"
                          autoComplete="off"
                          placeholder="wan1"
                          value={r.port}
                          onChange={(e) => setRows(wanRows.map((x) => (x.lineId === r.lineId ? { ...x, port: e.target.value } : x)))}
                        />
                      )}
                    </Field>
                    <Button size="md" variant="ghost" className="mt-6" aria-label={`Unlink ${l.name}`} onClick={() => setRows(wanRows.filter((x) => x.lineId !== r.lineId))}>
                      Unlink
                    </Button>
                  </div>
                )
              })}
              {unlinked.length > 0 ? (
                <div className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-2">
                  <Field label="Link a line">
                    {(p) => (
                      <NativeSelect {...p} value={pick} onChange={(e) => setPick(e.target.value)}>
                        <option value="">Choose a line…</option>
                        {unlinked.map((l) => {
                          const other = l.firewall_id !== null && l.firewall_id !== fw?.id ? fwName(l.firewall_id) : undefined
                          return (
                            <option key={l.id} value={l.id}>
                              {l.name}
                              {l.branch_name ? ` · ${l.branch_name}` : ''}
                              {other ? ` (now on ${other})` : ''}
                            </option>
                          )
                        })}
                      </NativeSelect>
                    )}
                  </Field>
                  <Button
                    icon={<Link2 />}
                    disabled={!pick}
                    onClick={() => {
                      const l = lineById(Number(pick))
                      if (!l) return
                      setRows([...wanRows, { lineId: l.id, port: l.firewall_port ?? '' }])
                      setPick('')
                    }}
                  >
                    Link
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </Section>

        {serverError ? (
          <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            {serverError}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}
