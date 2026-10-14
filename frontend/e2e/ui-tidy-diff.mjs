// Compares the "before" and "after" inventories written by ui-tidy-proof.spec.ts.
// Usage: node e2e/ui-tidy-diff.mjs   -> exit code 1 if anything from "before" is missing in "after".
import { readFileSync, readdirSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'test-results', 'ui-tidy')
const files = readdirSync(dir).filter((f) => f.startsWith('inventory-before-'))
const read = (f) => new Set(JSON.parse(readFileSync(join(dir, f), 'utf8')))
// Per page and width: "after" = the page itself + its opened "More filters" popover.
const groups = new Map()
for (const f of files) {
  const m = f.match(/^inventory-before-([\w-]+?)-(\d+)(-more)?\.json$/)
  if (!m) continue
  const key = `${m[1]} @${m[2]}`
  const g = groups.get(key) ?? { before: new Set(), after: new Set() }
  for (const s of read(f)) g.before.add(s)
  try {
    for (const s of read(f.replace('-before-', '-after-'))) g.after.add(s)
  } catch {
    console.log(`missing after file for ${f}`)
  }
  groups.set(key, g)
}
// A number under a tile (e.g. "1 unknown") only shows while it is above 0, and the demo data differs between two runs:
// these links come and go with the data, not with the layout.
const dataDependent = (s) => /^link \/(devices|rdp|lines|firewalls)\?[^:]*: # /.test(s)
let lost = 0
for (const [key, g] of groups) {
  const gone = [...g.before].filter((s) => !g.after.has(s) && !dataDependent(s))
  const added = [...g.after].filter((s) => !g.before.has(s))
  lost += gone.length
  console.log(`\n== ${key}: before ${g.before.size}, after ${g.after.size}, lost ${gone.length}, added ${added.length}`)
  for (const s of gone) console.log(`  LOST  ${s}`)
  for (const s of added) console.log(`  added ${s}`)
}
console.log(lost === 0 ? '\nRESULT: nothing lost' : `\nRESULT: ${lost} item(s) lost`)
process.exit(lost === 0 ? 0 : 1)

