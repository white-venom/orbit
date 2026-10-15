import { Inbox } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { Banner } from '@/components/ui/feedback'
import { ButtonLink } from '@/components/ui/button'
import { InstallAgentButton, type InstallTarget } from './install-agent-dialog'

/**
 * Shown on the page of a device that is waiting for approval (e.g. opened from a "New device" event): it isn't in
 * the lists and totals yet. People who may approve devices get a button to the Pending page.
 *
 * A PC known only from Remote Desktop sessions (`rdpOnly`) has no agent, so Orbit has no data from it: the notice says
 * so and offers the PC Helper install instead of the "already collects its data" text.
 */
export function PendingNotice({ rdpOnly = false, target }: { rdpOnly?: boolean; target?: InstallTarget | null }) {
  const { can } = useAuth()
  const approver = can('devices.manage')
  const pendingLink = approver ? (
    <ButtonLink to="/pending" size="sm">
      Approve on the Pending page
    </ButtonLink>
  ) : null
  if (rdpOnly) {
    return (
      <Banner
        kind="warn"
        icon={<Inbox />}
        title="Seen only through Remote Desktop"
        className="basis-full"
        action={
          <div className="flex flex-wrap items-center gap-2">
            <InstallAgentButton target={target} size="sm" label="Install PC Helper" />
            {pendingLink}
          </div>
        }
      >
        Orbit knows this PC only from its Remote Desktop sessions to a server, so it has no details from it. Install PC
        Helper on it to see its hardware, software and users. Approving it only places it in a room.
      </Banner>
    )
  }
  return (
    <Banner
      kind="warn"
      icon={<Inbox />}
      title="Waiting for approval"
      className="basis-full"
      action={pendingLink}
    >
      Orbit already collects its data, but it is not in the device lists and totals until{' '}
      {approver ? 'you approve it and choose its room' : 'an administrator approves it and chooses its room'}.
    </Banner>
  )
}
