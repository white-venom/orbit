// Add / edit a network (subnet) and remove it, on the Networks page. Needs devices.manage.
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Info } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import {
  cidrError,
  cidrSavedAs,
  networkInputHint,
  gatewayError,
  initialNetworkForm,
  networkBody,
  PURPOSES,
  purposeHint,
  purposeLabel,
  removeBlockReason,
  vlanError,
  type NetworkForm,
} from '@/lib/networks'
import type { Branch, Network, NetworkPurpose } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

type Form = NetworkForm

function invalidate(qc: ReturnType<typeof useQueryClient>) {
  void qc.invalidateQueries({ queryKey: ['networks'] })
  void qc.invalidateQueries({ queryKey: ['devices'] })
  void qc.invalidateQueries({ queryKey: ['overview'] })
}

export function NetworkDialog({ network, branches, onClose }: { network: Network | null; branches: Branch[]; onClose: () => void }) {
  const n = network
  const { user } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const allowNoBranch = user?.role === 'super_admin' || !!user?.scope.all
  const [form, setForm] = useState<Form>(() => initialNetworkForm(n))
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const set = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }))
  const fromFirewall = n?.source === 'firewall'

  const errors = {
    cidr: cidrError(form.cidr),
    gateway: gatewayError(form.gateway, form.cidr),
    vlan: vlanError(form.vlan),
    branch: !allowNoBranch && !form.branchId ? 'Choose a branch' : null,
  }
  const shown = touched ? errors : { cidr: null, gateway: null, vlan: null, branch: null }
  const savedAs = cidrSavedAs(form.cidr)
  // A public IP (e.g. a leased line's static IP) belongs on the Lines page; an office address alone gets its /24.
  const hint = fromFirewall ? null : networkInputHint(form.cidr)
  const navigate = useNavigate()
  function addAsLine(ip: string) {
    const q = new URLSearchParams({ add: 'internet', ip })
    if (form.name.trim()) q.set('name', form.name.trim())
    onClose()
    navigate(`/lines?${q.toString()}`)
  }

  const m = useMutation({
    mutationFn: async () => {
      const body = networkBody(form, n)
      if (!n) return api.createNetwork({ ...body, cidr: body.cidr ?? form.cidr.trim() })
      return Object.keys(body).length > 0 ? api.updateNetwork(n.id, body) : n
    },
    onSuccess: (saved) => {
      toast.success(n ? `${saved.cidr} saved` : `${saved.cidr} added`)
      invalidate(qc)
      onClose()
    },
    onError: (e) => setServerError(e instanceof Error ? e.message : 'Could not save the network'),
  })

  function submit() {
    setTouched(true)
    setServerError(null)
    if (Object.values(errors).some(Boolean)) return
    m.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={n ? `Edit ${n.cidr}` : 'Add network'}
      description="A subnet or IP range of the office. Its purpose tells Orbit whether devices on it should reach the internet."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            {n ? 'Save changes' : 'Add network'}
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
          <Field
            label="Network"
            error={hint ? null : shown.cidr}
            help={
              fromFirewall
                ? 'Reported by the firewall, so it cannot be changed here.'
                : hint?.kind === 'public'
                  ? (
                      <>
                        An internet (public) IP: it belongs on the Lines page.{' '}
                        <button type="button" className="font-medium text-accent underline" onClick={() => addAsLine(hint.ip)}>
                          Add it as an internet line
                        </button>
                      </>
                    )
                  : hint?.kind === 'host'
                    ? (
                        <>
                          Use the whole range:{' '}
                          <button type="button" className="font-mono font-medium text-accent underline" onClick={() => set({ cidr: hint.suggestion })}>
                            {hint.suggestion}
                          </button>
                        </>
                      )
                    : savedAs
                      ? `Saved as ${savedAs}`
                      : 'Address and prefix, e.g. 192.168.5.0/24'
            }
          >
            {(p) => (
              <Input
                {...p}
                className="font-mono"
                value={form.cidr}
                disabled={fromFirewall}
                placeholder="192.168.5.0/24"
                autoFocus={!n}
                onChange={(e) => set({ cidr: e.target.value })}
              />
            )}
          </Field>
          <Field label="Name" help="Optional, e.g. Accounts LAN or Guest Wi-Fi">
            {(p) => <Input {...p} value={form.name} maxLength={120} onChange={(e) => set({ name: e.target.value })} />}
          </Field>
          <Field label="Purpose" help={purposeHint[form.purpose]} className="sm:col-span-2">
            {(p) => (
              <NativeSelect {...p} value={form.purpose} onChange={(e) => set({ purpose: e.target.value as NetworkPurpose })}>
                {PURPOSES.map((x) => (
                  <option key={x} value={x}>
                    {purposeLabel[x]}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Branch" error={shown.branch} className="sm:col-span-2">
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
          <Field label="Gateway" error={shown.gateway} help="Optional, e.g. 192.168.5.1">
            {(p) => (
              <Input
                {...p}
                className="font-mono"
                inputMode="decimal"
                value={form.gateway}
                placeholder="192.168.5.1"
                onChange={(e) => set({ gateway: e.target.value })}
              />
            )}
          </Field>
          <Field label="VLAN" error={shown.vlan} help="Optional, 1 to 4094">
            {(p) => <Input {...p} inputMode="numeric" value={form.vlan} onChange={(e) => set({ vlan: e.target.value })} />}
          </Field>
        </div>
        {serverError ? (
          <p role="alert" className="flex items-start gap-2 rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            {serverError}
          </p>
        ) : null}
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

/** Confirm dialog naming the network, or an explanation when Orbit can't remove it. */
export function RemoveNetworkDialog({ network, onClose }: { network: Network; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [serverError, setServerError] = useState<string | null>(null)
  const blocked = removeBlockReason(network)
  const m = useMutation({
    mutationFn: () => api.deleteNetwork(network.id),
    onSuccess: () => {
      toast.success(`${network.cidr} removed`)
      invalidate(qc)
      onClose()
    },
    onError: (e) => setServerError(e instanceof Error ? e.message : 'Could not remove the network'),
  })
  if (blocked)
    return (
      <Dialog
        open
        onOpenChange={(v) => !v && onClose()}
        title={`${network.cidr} can't be removed`}
        footer={<Button onClick={onClose}>Close</Button>}
      >
        <p className="flex items-start gap-2 text-base text-muted">
          <Info className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
          {blocked}
        </p>
      </Dialog>
    )
  const label = network.name ? `${network.cidr} (${network.name})` : network.cidr
  return (
    <ConfirmDialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Remove ${network.cidr}?`}
      confirmLabel="Remove network"
      loading={m.isPending}
      onConfirm={() => m.mutate()}
      body={
        <div className="flex flex-col gap-2">
          <p>
            Orbit stops listing {label} and no longer scans it for devices without the agent.
            {network.source === 'agent'
              ? ' If a PC with the Orbit agent reports an address in it again, it comes back as a new network.'
              : ''}{' '}
            Nothing is changed on the network itself.
          </p>
          {serverError ? (
            <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
              {serverError}
            </p>
          ) : null}
        </div>
      }
    />
  )
}
