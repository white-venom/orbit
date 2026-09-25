import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { Branch } from '@/lib/types'
import { deviceTypeLabel } from '@/lib/status'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

const MANUAL_TYPES = ['switch', 'printer', 'server', 'pc', 'other'] as const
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

  const ipError = touched && !IP_RE.test(ip.trim()) ? 'Enter a valid IPv4 address (e.g. 192.168.5.20)' : null
  const nameError = touched && !hostname.trim() ? 'Name is required' : null
  const roomError = touched && !roomId ? 'Choose a room' : null

  const m = useMutation({
    mutationFn: () =>
      api.addDevice({ hostname: hostname.trim(), type, ip: ip.trim(), room_id: Number(roomId), notes: notes.trim() || undefined }),
    onSuccess: (d) => {
      toast.success(`${d.hostname} added`)
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['tree'] })
      onOpenChange(false)
      setHostname('')
      setIp('')
      setNotes('')
      setTouched(false)
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not add the device'),
  })

  function submit() {
    setTouched(true)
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
        <Field label="Branch → Room" error={roomError}>
          {(p) => (
            <NativeSelect {...p} value={roomId} onChange={(e) => setRoomId(e.target.value)}>
              <option value="">Choose a room…</option>
              {branches.map((b) => (
                <optgroup key={b.id} label={b.name}>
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
        <Field label="Notes" help="Optional: model, location, etc.">
          {(p) => <Input {...p} value={notes} onChange={(e) => setNotes(e.target.value)} />}
        </Field>
      </form>
    </Dialog>
  )
}
