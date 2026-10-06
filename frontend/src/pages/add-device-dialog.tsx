import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { hidePasswords } from '@/lib/hide-passwords'
import type { Branch, SwitchSnmp } from '@/lib/types'
import { deviceTypeLabel } from '@/lib/status'
import { emptySnmpV3, snmpV3Body, type SnmpV3Value } from '@/lib/snmp'
import { SnmpV3Fields } from '@/components/snmp-fields'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { PasswordInput } from '@/components/ui/password-input'
import { useToast } from '@/components/ui/toast'

const MANUAL_TYPES = ['switch', 'printer', 'server', 'shared_pc', 'pc', 'other'] as const
const IP_RE = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/

/** Manual add for agentless devices (switches, printers, CCTV…). Agent devices add themselves. */
export function AddDeviceDialog({
  open,
  onOpenChange,
  branches,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  branches: Branch[]
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const [hostname, setHostname] = useState('')
  const [type, setType] = useState<string>('switch')
  const [ip, setIp] = useState('')
  const [roomId, setRoomId] = useState<string>('')
  const [notes, setNotes] = useState('')
  const [touched, setTouched] = useState(false)
  // SNMP for switches (used when Orbit runs on Zabbix; secrets go only to Zabbix).
  const [snmpVersion, setSnmpVersion] = useState<'2c' | '3'>('2c')
  const [community, setCommunity] = useState('')
  const [v3, setV3] = useState<SnmpV3Value>(() => emptySnmpV3())
  const [vendorTemplate, setVendorTemplate] = useState('')

  function snmpBody(): SwitchSnmp | undefined {
    if (type !== 'switch') return undefined
    const vendor = vendorTemplate.trim() || undefined
    if (snmpVersion === '3') return { ...snmpV3Body(v3), version: '3', vendor_template: vendor }
    if (!community && !vendor) return undefined
    return { version: '2c', community: community || undefined, vendor_template: vendor }
  }

  const ipError = touched && !IP_RE.test(ip.trim()) ? 'Enter a valid IPv4 address (e.g. 192.168.5.20)' : null
  const nameError = touched && !hostname.trim() ? 'Name is required' : null
  const roomError = touched && !roomId ? 'Choose a room' : null

  const m = useMutation({
    mutationFn: () =>
      api.addDevice({
        hostname: hostname.trim(),
        type,
        ip: ip.trim(),
        room_id: Number(roomId),
        notes: notes.trim() || undefined,
        snmp: snmpBody(),
      }),
    onSuccess: (d) => {
      toast.success(`${d.hostname} added`)
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['tree'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
      onOpenChange(false)
      setHostname('')
      setIp('')
      setNotes('')
      setCommunity('')
      setV3((v) => ({ ...v, authPass: '', privPass: '' }))
      setTouched(false)
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not add the device'),
  })

  function submit() {
    setTouched(true)
    hidePasswords() // Add device sits in the footer, outside the form
    if (!hostname.trim() || !IP_RE.test(ip.trim()) || !roomId) return
    m.mutate()
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Add device"
      description="For devices without an agent (switches, printers, CCTV). PCs add themselves once the agent is installed."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            Add device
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
        <Field label="Name" error={nameError}>
          {(p) => <Input {...p} value={hostname} onChange={(e) => setHostname(e.target.value)} placeholder="HO-R1-SW01" />}
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Type">
            {(p) => (
              <NativeSelect {...p} value={type} onChange={(e) => setType(e.target.value)}>
                {MANUAL_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {deviceTypeLabel[t]}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="IP address" error={ipError}>
            {(p) => <Input {...p} className="font-mono" value={ip} onChange={(e) => setIp(e.target.value)} placeholder="192.168.5.20" />}
          </Field>
        </div>
        <Field
          label="Branch → Room"
          error={roomError}
          help={
            branches.every((b) => b.rooms.length === 0) ? (
              <>
                No rooms yet.{' '}
                <Link to="/admin/locations" className="font-medium text-link hover:underline" onClick={() => onOpenChange(false)}>
                  Add a branch and room in Locations
                </Link>{' '}
                first.
              </>
            ) : undefined
          }
        >
          {(p) => (
            <NativeSelect {...p} value={roomId} onChange={(e) => setRoomId(e.target.value)}>
              <option value="">Choose a room…</option>
              {branches.map((b) => (
                <optgroup key={b.id} label={b.name}>
                  {b.rooms.length === 0 ? (
                    <option disabled value="">
                      No rooms yet. Add one in Locations
                    </option>
                  ) : null}
                  {b.rooms.map((r) => (
                    <option key={r.id} value={r.id}>
                      {b.name} → {r.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </NativeSelect>
          )}
        </Field>
        {type === 'switch' ? (
          <fieldset className="flex flex-col gap-3 rounded-md border border-border p-3">
            <legend className="px-1 text-sm font-medium text-text">SNMP for port monitoring</legend>
            <p className="text-xs text-subtle">
              Orbit adds the switch to Zabbix with these settings. Leave them empty to use the Zabbix defaults. Passwords are
              kept only in Zabbix.
            </p>
            <div className="grid grid-cols-2 gap-3">
              <Field label="SNMP version">
                {(p) => (
                  <NativeSelect {...p} value={snmpVersion} onChange={(e) => setSnmpVersion(e.target.value as '2c' | '3')}>
                    <option value="2c">v2c</option>
                    <option value="3">v3 (recommended)</option>
                  </NativeSelect>
                )}
              </Field>
              {snmpVersion === '2c' ? (
                <Field label="Community">
                  {(p) => <PasswordInput {...p} kind="secret" autoComplete="off" value={community} onChange={(e) => setCommunity(e.target.value)} />}
                </Field>
              ) : null}
            </div>
            {snmpVersion === '3' ? <SnmpV3Fields value={v3} onChange={(patch) => setV3((v) => ({ ...v, ...patch }))} /> : null}
            <Field label="Zabbix template" help="Optional vendor template, e.g. Cisco IOS by SNMP. Default: the generic one.">
              {(p) => <Input {...p} value={vendorTemplate} onChange={(e) => setVendorTemplate(e.target.value)} />}
            </Field>
          </fieldset>
        ) : null}
        <Field label="Notes" help="Optional: model, location, etc.">
          {(p) => <Input {...p} value={notes} onChange={(e) => setNotes(e.target.value)} />}
        </Field>
      </form>
    </Dialog>
  )
}
