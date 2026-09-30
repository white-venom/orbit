// The control buttons in a device page's header (Phase 2): remote session, screenshot, power. Each feature keeps
// its own button in its own file; this only lines them up.
import type { DeviceDetail } from '@/lib/types'
import { RemoteButton } from './remote-button'
import { ScreenshotButton } from './screenshot-button'
import { PowerMenu } from './power-menu'

export function DeviceControls({ d }: { d: DeviceDetail }) {
  return (
    <>
      <RemoteButton d={d} />
      <ScreenshotButton d={d} />
      <PowerMenu d={d} />
    </>
  )
}