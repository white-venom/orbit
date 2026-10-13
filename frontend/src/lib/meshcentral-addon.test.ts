// Orbit's add-on for MeshCentral's guest page (infra/meshcentral/web/public/scripts/custom.js, queue item T4): it asks
// for the Windows session in "tsid" only on /sharing, only for a sane id, only when the page looks like MeshCentral
// 1.2.6's (connectDesktop(e, contype, tsid, consent) passing options.tsid), never for Intel AMT, and keeps a session
// MeshCentral's own code passes. Run in jsdom like the real page: the script is evaluated as it is shipped.
/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

// Read from disk (outside the frontend folder, where Vite's import rules don't reach); tests run in frontend/.
const addon = readFileSync(resolve(process.cwd(), '../infra/meshcentral/web/public/scripts/custom.js'), 'utf8')

type Connect = ((e: unknown, contype?: number | null, tsid?: number | null, consent?: number) => unknown) & {
  orbitSession?: boolean
}
const w = window as unknown as { connectDesktop?: Connect }

/** Opens `path` with a 1.2.6-like connectDesktop (or `fn`), runs the add-on, and returns the calls that reach it. */
function page(path: string, fn?: Connect): { calls: unknown[][]; original: Connect } {
  window.history.replaceState(null, '', path)
  const calls: unknown[][] = []
  const original: Connect =
    fn ??
    function (e: unknown, contype?: number | null, tsid?: number | null, consent?: number) {
      const desktop = { options: {} as Record<string, unknown> }
      if (tsid != null) desktop.options.tsid = tsid
      calls.push([e, contype, desktop.options.tsid ?? null, consent])
    }
  w.connectDesktop = original
  new Function(addon)()
  return { calls, original }
}

const badge = () => document.getElementById('orbitSessionBadge')

afterEach(() => {
  badge()?.remove()
  delete w.connectDesktop
})

describe('MeshCentral guest page add-on', () => {
  it('asks for the session in tsid when the desktop connects, and says so', () => {
    const { calls, original } = page('/sharing?c=abc@$d&tsid=3')
    expect(w.connectDesktop).not.toBe(original)
    w.connectDesktop!(null, 3)
    w.connectDesktop!(null, 1, undefined, 8)
    expect(calls).toEqual([
      [null, 3, 3, undefined],
      [null, 1, 3, 8],
    ])
    expect(badge()?.textContent).toBe('Orbit asked for Windows session 3')
    expect(badge()?.getAttribute('role')).toBe('status')
  })

  it("keeps a session MeshCentral's own code passes, and leaves Intel AMT alone", () => {
    const { calls } = page('/sharing?tsid=7&c=x')
    w.connectDesktop!(null, 1, 12)
    w.connectDesktop!(null, 2)
    expect(calls).toEqual([
      [null, 1, 12, undefined],
      [null, 2, null, undefined],
    ])
  })

  it('does nothing on other pages or without a sane session id', () => {
    for (const path of [
      '/',
      '/login?tsid=3',
      '/sharingx?tsid=3',
      '/sharing?c=x',
      '/sharing?tsid=70000',
      '/sharing?tsid=123456',
      '/sharing?tsid=3abc',
      '/sharing?tsid=%3Cscript%3E',
      '/sharing?xtsid=3',
    ]) {
      const { original } = page(path)
      expect(w.connectDesktop, path).toBe(original)
      expect(badge(), path).toBeNull()
    }
  })

  it('leaves another MeshCentral version untouched and says the console is shown', () => {
    const other: Connect = function (e: unknown, contype?: number | null) {
      return [e, contype]
    }
    const { original } = page('/sharing?tsid=3', other)
    expect(w.connectDesktop).toBe(original)
    expect(badge()?.textContent).toBe("Orbit couldn't ask for Windows session 3 on this MeshCentral version: this is the console")
  })

  it('hooks once, and only after the page has defined connectDesktop', () => {
    page('/sharing?tsid=4')
    const first = w.connectDesktop
    new Function(addon)()
    expect(w.connectDesktop).toBe(first)
    expect(document.querySelectorAll('#orbitSessionBadge')).toHaveLength(1)
  })
})
