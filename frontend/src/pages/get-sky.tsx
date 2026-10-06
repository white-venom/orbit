// Decorative night sky for the public /get page: stars, a ringed planet and an orbit line. Pure SVG + CSS (see
// get-page.css): no images, no scripts, nothing from the internet. Hidden from screen readers; motion stops when the PC
// asks for less motion.
import { useMemo } from 'react'

type Star = { x: number; y: number; r: number; tone: 'plain' | 'warm' | 'cool'; twinkle: number }

/** A fixed pseudo-random sky (the same on every visit, so there is no flicker between renders). */
function makeStars(count: number): Star[] {
  let seed = 20260924
  const next = () => {
    seed = (seed * 1664525 + 1013904223) % 4294967296
    return seed / 4294967296
  }
  return Array.from({ length: count }, (_, i) => {
    const t = next()
    return {
      x: Math.round(next() * 1000),
      y: Math.round(next() * 700),
      r: t > 0.93 ? 1.8 : t > 0.7 ? 1.2 : 0.8,
      tone: t > 0.85 ? 'warm' : t > 0.6 ? 'cool' : 'plain',
      twinkle: i % 3 === 0 ? (i % 5) + 1 : 0,
    }
  })
}

export function GetSky() {
  const stars = useMemo(() => makeStars(70), [])
  return (
    <div className="get-sky" aria-hidden="true">
      <svg viewBox="0 0 1000 700" preserveAspectRatio="xMidYMid slice" focusable="false">
        {stars.map((s, i) => (
          <circle key={i} cx={s.x} cy={s.y} r={s.r} className={`get-star get-star-${s.tone}${s.twinkle ? ` get-tw${s.twinkle}` : ''}`} />
        ))}
      </svg>
      <svg className="get-planet" viewBox="0 0 400 300" focusable="false">
        <defs>
          <radialGradient id="get-planet-body" cx="32%" cy="28%" r="80%">
            <stop offset="0%" stopColor="#3B4F9A" />
            <stop offset="55%" stopColor="#1A2552" />
            <stop offset="100%" stopColor="#0A1030" />
          </radialGradient>
          <clipPath id="get-ring-front">
            <rect x="0" y="150" width="400" height="150" />
          </clipPath>
        </defs>
        <ellipse cx="200" cy="150" rx="190" ry="48" className="get-ring" transform="rotate(-14 200 150)" />
        <circle cx="200" cy="150" r="86" fill="url(#get-planet-body)" />
        <ellipse cx="200" cy="150" rx="190" ry="48" className="get-ring" transform="rotate(-14 200 150)" clipPath="url(#get-ring-front)" />
        <circle cx="52" cy="86" r="4" className="get-moon" />
      </svg>
    </div>
  )
}
