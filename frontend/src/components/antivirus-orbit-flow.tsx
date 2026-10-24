// "How it looks in Orbit" on Admin > Antivirus guides (request 139): a short video and screenshots of the flow
// from the Devices list to the antivirus notice, the guide and the update button. Files: public/av-guides/orbit/.
const BASE = '/av-guides/orbit'

export const ORBIT_FLOW_VIDEO = { src: `${BASE}/orbit-av-notice.webm`, title: 'Orbit antivirus flow, step by step' }

export const ORBIT_FLOW_STEPS: { file: string; caption: string }[] = [
  { file: 'orbit-step-1.png', caption: 'The Devices list. Open "More filters".' },
  { file: 'orbit-step-2.png', caption: 'Filter "May block Orbit": only PCs with an antivirus that can block PC Helper.' },
  { file: 'orbit-step-3.png', caption: 'The PC page shows a notice: 360 Total Security may block PC Helper.' },
  { file: 'orbit-step-4.png', caption: '"Show everything": what it may affect and the steps for 360 Total Security.' },
  { file: 'orbit-step-5.png', caption: 'Copy each folder path with its Copy button, then paste it into the antivirus trusted list.' },
  { file: 'orbit-step-6.png', caption: 'After trusting the folders, use "Update to latest" or "Repair PC Helper" on the PC page.' },
  { file: 'orbit-step-7.png', caption: 'Admin > Antivirus guides: a guide for each antivirus product.' },
  { file: 'orbit-step-8.png', caption: 'Search a product, open it, and follow the steps (Quick Heal shown).' },
]

/** `bare`: inside a section that already shows the title (the guides page); the heading stays for screen readers. */
export function OrbitFlowSection({ bare = false }: { bare?: boolean }) {
  return (
    <section
      className={bare ? '' : 'rounded-lg border border-border bg-surface p-3'}
      aria-labelledby="av-orbit-flow-h"
      data-testid="av-orbit-flow"
    >
      <h2 id="av-orbit-flow-h" className={bare ? 'sr-only' : 'mb-2 font-medium'}>
        How it looks in Orbit
      </h2>
      <video
        className="w-full max-w-3xl rounded border border-border"
        controls
        preload="none"
        muted
        playsInline
        aria-label={ORBIT_FLOW_VIDEO.title}
      >
        <source src={ORBIT_FLOW_VIDEO.src} type="video/webm" />
        Your browser can't play this video. The screenshots below show the same steps.
      </video>
      <ol className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {ORBIT_FLOW_STEPS.map((s, i) => (
          <li key={s.file}>
            <figure>
              <img
                src={`${BASE}/${s.file}`}
                alt={`Step ${i + 1}: ${s.caption}`}
                loading="lazy"
                width={1366}
                height={768}
                className="w-full rounded border border-border"
              />
              <figcaption className="mt-1 text-sm text-subtle">
                {i + 1}. {s.caption}
              </figcaption>
            </figure>
          </li>
        ))}
      </ol>
    </section>
  )
}
