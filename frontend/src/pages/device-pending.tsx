import { Inbox } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { Banner } from '@/components/ui/feedback'
import { ButtonLink } from '@/components/ui/button'

/**
 * Shown on the page of a device that is waiting for approval (e.g. opened from a "New device" event): it isn't in
 * the lists and totals yet. People who may approve devices get a button to the Pending page.
 */
export function PendingNotice() {
  const { can } = useAuth()
  const approver = can('devices.manage')
  return (
    <Banner
      kind="warn"
      icon={<Inbox />}
      title="Waiting for approval"
      className="basis-full"
      action={
        approver ? (
          <ButtonLink to="/pending" size="sm">
            Approve on the Pending page
          </ButtonLink>
        ) : null
      }
    >
      Orbit already collects its data, but it is not in the device lists and totals until{' '}
      {approver ? 'you approve it and choose its room' : 'an administrator approves it and chooses its room'}.
    </Banner>
  )
}
