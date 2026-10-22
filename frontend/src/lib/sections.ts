// Drop-down sections (Agent updates): open or closed is remembered per browser. Storage can be blocked or missing
// (private window, previews), so every access is wrapped and the page works without it.
const PREFIX = 'orbit.section.'

function store(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

/** The remembered choice, else `fallback`. */
export function readSectionOpen(id: string, fallback: boolean): boolean {
  try {
    const v = store()?.getItem(PREFIX + id)
    return v === '1' ? true : v === '0' ? false : fallback
  } catch {
    return fallback
  }
}

export function writeSectionOpen(id: string, open: boolean): void {
  try {
    store()?.setItem(PREFIX + id, open ? '1' : '0')
  } catch {
    /* not remembered; fine */
  }
}

/** The remembered choice, or null when the person never chose (the section then follows its default / attention). */
export function readSectionChoice(id: string): boolean | null {
  try {
    const v = store()?.getItem(PREFIX + id)
    return v === '1' ? true : v === '0' ? false : null
  } catch {
    return null
  }
}
