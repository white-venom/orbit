// QR codes for the Install codes page: the bundled `qrcode` package encodes, we draw the SVG path ourselves.
import QRCode from 'qrcode'

/** Modules of white border the QR standard asks for. */
export const QR_QUIET_ZONE = 4

/** The SVG path of the dark modules (one unit per module) and the full size with the quiet zone. */
export function qrPath(value: string): { d: string; size: number } {
  const qr = QRCode.create(value, { errorCorrectionLevel: 'M' })
  const n = qr.modules.size
  let d = ''
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) if (qr.modules.get(y, x)) d += `M${x + QR_QUIET_ZONE} ${y + QR_QUIET_ZONE}h1v1h-1z`
  }
  return { d, size: n + QR_QUIET_ZONE * 2 }
}
