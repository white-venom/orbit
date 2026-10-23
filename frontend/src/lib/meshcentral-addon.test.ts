// Orbit's add-on for MeshCentral's guest page (infra/meshcentral/web/public/scripts/custom.js, queue item T4): it asks
// for the Windows session in "tsid" only on /sharing, only for a sane id, only when the page looks like MeshCentral
// 1.2.6's (connectDesktop(e, contype, tsid, consent) passing options.tsid; 1.3.0 ships the same page), never for Intel AMT, and keeps a session
// MeshCentral's own code passes. When the desktop opens it reads MeshCentral's viewer list once: if the running desktop
// was started for another screen than this link asked for, it disconnects and says why. Run in jsdom like the real
// page: the script is evaluated as it is shipped.
/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

// Read from disk (outside the frontend folder, where Vite's import rules don't reach); tests run in frontend/.
const addon = readFileSync(resolve(process.cwd(), '../infra/meshcentral/web/public/scripts/custom.js'), 'utf8')

type Connect = ((e: unknown, contype?: number | null, tsid?: number | null, consent?: number) => unknown) & {
  orbitSession?: boolean
}
interface Desktop {
  options: Record<string, unknown>
  onMetadataChange: (m: unknown) => void
}
const w = window as unknown as { connectDesktop?: Connect; desktop?: Desktop | null }

/** Opens `path` with a 1.2.6-like connectDesktop (or `fn`): like the real page, a call while a desktop exists
 *  disconnects it. Runs the add-on and returns what reached the page. */
function page(path: string, fn?: Connect): { calls: unknown[][]; seen: unknown[]; original: Connect } {
  window.history.replaceState(null, '', path)
  const calls: unknown[][] = []
  const seen: unknown[] = []
  const original: Connect =
    fn ??
    function (e: unknown, contype?: number | null, tsid?: number | null, consent?: number) {
      if (w.desktop) {
        calls.push(['disconnect', contype])
        w.desktop = null
        return
      }
      const desktop: Desktop = { options: {}, onMetadataChange: (m) => seen.push(m) }
      if (tsid != null) desktop.options.tsid = tsid
      w.desktop = desktop
      calls.push([e, contype, desktop.options.tsid ?? null, consent])
    }
  w.connectDesktop = original
  w.desktop = null
  new Function(addon)()
  return { calls, seen, original }
}

const badge = () => document.getElementById('orbitSessionBadge')
/** A viewer key as MeshCentral sends it: "<user id>/guest:<base64 guest name>". */
const viewer = (guest: string) => `user//orbitadmin/guest:${btoa(guest)}`
const metadata = (...keys: string[]) => ({ users: Object.fromEntries(keys.map((k) => [k, 1])), startTime: 1 })

afterEach(() => {
  badge()?.remove()
  delete w.connectDesktop
  delete w.desktop
})

describe('MeshCentral guest page add-on: asking for a session', () => {
  it('asks for the session in tsid when the desktop connects, and says so', () => {
    const { calls, original } = page('/sharing?c=abc@$d&tsid=3')
    expect(w.connectDesktop).not.toBe(original)
    w.connectDesktop!(null, 3)
    expect(calls).toEqual([[null, 3, 3, undefined]])
    w.connectDesktop!(null, 0) // the Disconnect button
    w.connectDesktop!(null, 1, undefined, 8)
    expect(calls.slice(1)).toEqual([
      ['disconnect', 0],
      [null, 1, 3, 8],
    ])
    expect(badge()?.textContent).toBe('Orbit asked for Windows session 3')
    expect(badge()?.getAttribute('role')).toBe('status')
  })

  it("keeps a session MeshCentral's own code passes, and leaves Intel AMT alone", () => {
    const { calls } = page('/sharing?tsid=7&c=x')
    w.connectDesktop!(null, 1, 12)
    w.desktop = null
    w.connectDesktop!(null, 2)
    expect(calls).toEqual([
      [null, 1, 12, undefined],
      [null, 2, null, undefined],
    ])
  })

  it('a console link asks for no session, and says it asked for the console', () => {
    const { calls } = page('/sharing?c=x&orbit=console')
    w.connectDesktop!(null, 3)
    expect(calls).toEqual([[null, 3, null, undefined]])
    expect(badge()?.textContent).toBe('Orbit asked for the console')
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
      '/sharing?orbit=consoles',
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

describe('MeshCentral guest page add-on: checking the running desktop when it opens', () => {
  it('goes on when the first viewer asked for the same screen', () => {
    const { calls, seen } = page('/sharing?tsid=3')
    w.connectDesktop!(null, 3)
    const m = metadata(viewer('Orbit: Asha Rao (session 3)'), viewer('Orbit: Ravi (session 3)'))
    w.desktop!.onMetadataChange(m)
    expect(seen).toEqual([m]) // the page's own handler still runs
    expect(calls).toEqual([[null, 3, 3, undefined]])
    expect(badge()?.textContent).toBe('Orbit asked for Windows session 3')
  })

  it('disconnects when someone else started the desktop for another screen, and says why', () => {
    const { calls, seen } = page('/sharing?tsid=3')
    w.connectDesktop!(null, 3)
    w.desktop!.onMetadataChange(metadata(viewer('Orbit: Asha Rao (session 5)'), viewer('Orbit: Me (session 3)')))
    expect(calls).toEqual([
      [null, 3, 3, undefined],
      ['disconnect', 0],
    ])
    expect(seen).toEqual([])
    expect(badge()?.textContent).toBe(
      'Orbit stopped this desktop: it would show Windows session 5, but this link asked for Windows session 3. ' +
        'Someone may already be viewing that screen: try again when they have closed it.',
    )
  })

  it('disconnects a link whose tsid was edited (its own tag says what Orbit made it for)', () => {
    const { calls } = page('/sharing?orbit=console&tsid=3')
    w.connectDesktop!(null, 3)
    w.desktop!.onMetadataChange(metadata(viewer('Orbit: Me (console)')))
    expect(calls.at(-1)).toEqual(['disconnect', 0])
    expect(badge()?.textContent).toMatch(/^Orbit stopped this desktop: it would show the console, but this link asked for Windows session 3\./)
  })

  it('disconnects a console link that would join a session, or a desktop Orbit cannot name', () => {
    for (const first of [viewer('Orbit: Asha (session 3)'), 'user//admin', viewer('Orbit: untagged'), 'user//x/guest:%%%']) {
      const { calls } = page('/sharing?orbit=console')
      w.connectDesktop!(null, 3)
      w.desktop!.onMetadataChange(metadata(first))
      expect(calls.at(-1), first).toEqual(['disconnect', 0])
      expect(badge()?.textContent, first).toMatch(/^Orbit stopped this desktop/)
      badge()?.remove()
    }
  })

  it('checks only the first viewer list of a connection', () => {
    const { calls, seen } = page('/sharing?orbit=console')
    w.connectDesktop!(null, 3)
    w.desktop!.onMetadataChange(metadata(viewer('Orbit: Me (console)')))
    // Later lists (people joining or leaving) don't change what the running desktop shows.
    w.desktop!.onMetadataChange(metadata(viewer('Orbit: Other (session 9)')))
    expect(calls).toEqual([[null, 3, null, undefined]])
    expect(seen).toHaveLength(2)
  })
})

describe('MeshCentral guest page add-on: Ctrl+Alt+Del button', () => {
  type CadWindow = { desktop?: { State: number } | null; sendCAD?: () => void; updateDesktopButtons?: () => void }
  const cw = window as unknown as CadWindow

  /** A guest page toolbar like 1.2.6's: Disconnect, then the key list (hidden on view-only links). */
  function toolbar(path: string, opts: { state: number; viewOnly?: boolean }) {
    window.history.replaceState(null, '', path)
    document.body.innerHTML =
      '<div><span id="connectbutton1span"></span><span id="disconnectbutton1span"><input type="button" value="Disconnect"></span></div>' +
      `<select id="deskkeys" style="${opts.viewOnly ? 'display:none' : ''}"><option value="10">Ctrl+Alt+Del</option></select>`
    const sent: string[] = []
    cw.desktop = { State: opts.state }
    cw.sendCAD = () => sent.push('cad')
    cw.updateDesktopButtons = () => undefined
    new Function(addon)()
    const button = document.getElementById('orbitCadButton') as HTMLInputElement | null
    return { sent, button, span: document.getElementById('orbitCadButtonSpan') }
  }

  afterEach(() => {
    document.body.innerHTML = ''
    delete cw.desktop
    delete cw.sendCAD
    delete cw.updateDesktopButtons
  })

  it('sits right after Disconnect on every remote link and sends Ctrl+Alt+Del while connected', () => {
    const { sent, button, span } = toolbar('/sharing?c=abc', { state: 3 })
    expect(button?.value).toBe('Ctrl+Alt+Del')
    expect(span?.previousElementSibling?.id).toBe('disconnectbutton1span')
    expect(span?.style.display).toBe('')
    button!.click()
    expect(sent).toEqual(['cad'])
  })

  it('stays hidden and sends nothing when not connected, and appears once MeshCentral connects', () => {
    const { sent, button, span } = toolbar('/sharing?c=abc', { state: 0 })
    expect(span?.style.display).toBe('none')
    button!.click()
    expect(sent).toEqual([])
    cw.desktop = { State: 3 }
    cw.updateDesktopButtons!()
    expect(span?.style.display).toBe('')
  })

  it('is not shown on a view-only link, which says why instead', () => {
    const { span } = toolbar('/sharing?c=abc', { state: 3, viewOnly: true })
    expect(span?.style.display).toBe('none')
    const note = document.getElementById('orbitCadButtonNote')
    expect(note?.style.display).toBe('')
    expect(note?.textContent).toContain('View only')
  })

  it('shows no view-only note on a control link or before it connects', () => {
    toolbar('/sharing?c=abc', { state: 3 })
    expect(document.getElementById('orbitCadButtonNote')?.style.display).toBe('none')
    document.body.innerHTML = ''
    toolbar('/sharing?c=abc', { state: 0, viewOnly: true })
    expect(document.getElementById('orbitCadButtonNote')?.style.display).toBe('none')
  })

  it('does nothing outside the guest page', () => {
    const { button } = toolbar('/other', { state: 3 })
    expect(button).toBeNull()
  })
})
