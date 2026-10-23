// The control buttons in a device page's header (Phase 2): remote session, screenshot, power. Each feature keeps
// its own button in its own file; this only lines them up. A Linux device (lib/linux.ts) gets remote and power only:
// screenshots are Windows-only (the page says so under its title).
import type { DeviceDetail } from '@/lib/types'
import { isLinux } from '@/lib/status'
import { RemoteButton } from './remote-button'
import { ScreenshotButton } from './screenshot-button'
import { PowerMenu } from './power-menu'
import { OrbitServicesButton } from './orbit-services-button'
import { HelperRepairButton } from './helper-repair-button'
import { DashboardPcButton } from './dashboard-pc'

export function DeviceControls({ d }: { d: DeviceDetail }) {
  return (
    <>
      <RemoteButton d={d} />
      {isLinux(d) ? null : <ScreenshotButton d={d} />}
      <PowerMenu d={d} />
      {/* Request 116: Windows PCs, devices.manage + remote.control (the button hides itself otherwise). */}
      <OrbitServicesButton d={d} />
      {/* Request 142: reinstall PC Helper through remote control (same rights; hides itself otherwise). */}
      <HelperRepairButton d={d} />
      {/* Request 152: Dashboard PC on / off (same rights; hides itself otherwise). */}
      <DashboardPcButton d={d} />
    </>
  )
}
