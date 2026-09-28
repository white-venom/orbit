# Orbit Design System — MASTER

This is the source of truth for how Orbit looks and behaves. Page-specific overrides live in `pages/<page>.md`; if a page file doesn't exist, this file applies.

Code lives in `frontend/src/styles/tokens.css` (tokens) and `frontend/src/components/ui/` (components). **Components never use raw hex, px font sizes or ad-hoc colours — only tokens.**

---

## 1. Principles
1. **Calm by default, loud only when broken.** Most of the screen is neutral grey. Colour is spent almost entirely on status: green when things are fine, amber when they're degraded, red when they're down. If everything is green, the page should feel quiet.
2. **Status is never colour alone.** Every status shows a dot or icon **plus** a text label ("Online", "LAN only", "Offline"). This helps colour-blind users and printed screenshots.
3. **Dense but readable.** This is an operations tool for 170+ machines.
   - Tables are compact: 36 px rows and 13 px text.
   - Numbers use tabular figures.
   - IPs, hostnames and serials use a monospace face so they line up.
4. **Show freshness.** All live data shows "Updated 12s ago". After 3 minutes it turns amber and says "Stale". Never show old data as if it were live.
5. **No gimmicks.**
   - No gradients, glassmorphism, glow, neon or 3D.
   - No emoji icons and no decorative animation.
   - Shadows appear only on floating layers (menus, dialogs, toasts).
6. **Non-coders use it.** Use plain English labels instead of jargon ("Internet OK" rather than "WAN reachable"). Put a short tooltip on any technical term. Every destructive action gets a confirm dialog that names the target.

## 2. Style
- **Swiss / minimal.** Grid-based, flat surfaces separated by 1 px borders, a clear type hierarchy and generous alignment. It's derived from the ui-ux-pro-max "Minimalism & Swiss Style" recommendation for enterprise dashboards (dials: variance 3, motion 2, density 8).
- **Themes:** light and dark are both first-class.
  - The default follows the OS (`prefers-color-scheme`).
  - The user can override it in the top bar, and the choice is stored in localStorage.
  - Theme is applied by setting `data-theme` on `<html>`.

## 3. Colour tokens
Primitive → semantic → component. All pairs below are checked for WCAG AA contrast (text ≥ 4.5:1, UI marks ≥ 3:1).

### Semantic (light / dark)
| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#F6F7F9` | `#0B111B` | App background |
| `--surface` | `#FFFFFF` | `#111926` | Cards, tables, sidebar |
| `--surface-2` | `#EEF1F5` | `#172131` | Table header, hover row, input bg |
| `--surface-3` | `#E4E8EE` | `#1E2A3D` | Pressed/selected |
| `--border` | `#E2E6EC` | `#223047` | Dividers, card borders |
| `--border-strong` | `#C7CFDA` | `#33445E` | Inputs, focusable outlines |
| `--text` | `#0F172A` | `#E6EAF0` | Primary text (17.8 / 14.6 : 1) |
| `--text-muted` | `#475569` | `#A6B0BF` | Secondary text (7.6 / 8.0 : 1) |
| `--text-subtle` | `#5B6A7E` | `#8A96A8` | Captions, meta (5.5 / 5.9 : 1) |
| `--primary` | `#2563EB` | `#2563EB` | Primary buttons, selected nav, links (light). Dark was `#3B82F6`, but white text on it is only 3.7 : 1 (changed 2026-09-25 after the axe scan). |
| `--primary-hover` | `#1D4ED8` | `#1D4ED8` | |
| `--on-primary` | `#FFFFFF` | `#FFFFFF` | Text on primary (5.2 : 1 in both themes) |
| `--danger` | `#DC2626` | `#DC2626` | Filled confirm button (`danger-solid`), white text 4.8 : 1. Dark used the crit dot `#EF4444`, only 3.8 : 1 (changed 2026-09-25 after the axe scan). |
| `--link` | `#1D4ED8` | `#60A5FA` | Inline links |
| `--ring` | `#2563EB` | `#60A5FA` | Focus ring (2 px + 2 px offset) |

### Status (the only "loud" colours)
| Status | Meaning | Text L / D | Dot L / D | Soft bg L / D |
|---|---|---|---|---|
| `ok` | Online, Internet OK, line up, healthy | `#166534` / `#4ADE80` | `#16A34A` / `#22C55E` | `#ECFDF3` / `#12291F` |
| `warn` | LAN only, degraded, idle, stale, pending | `#92400E` / `#FBBF24` | `#D97706` / `#F59E0B` | `#FFF7E6` / `#2B2413` |
| `crit` | Offline, down, critical | `#B91C1C` / `#F87171` | `#DC2626` / `#EF4444` | `#FEF1F1` / `#2E1719` |
| `info` | Informational, new device | `#1D4ED8` / `#60A5FA` | `#2563EB` / `#3B82F6` | `#EEF4FF` / `#15233D` |
| `unknown` | No data yet, unknown device | `#475569` / `#A6B0BF` | `#7C8BA0` / `#64748B` | `#F1F4F8` / `#1C2533` |

**Mapping from API enums to status tokens:**
| API value | Label (UI) | Token |
|---|---|---|
| online_state `online` / `offline` / `unknown` | Online / Offline / Unknown | ok / crit / unknown |
| internet_state `internet_ok` / `lan_only` / `offline` / `unknown` | Internet OK / LAN only / Offline / Unknown | ok / warn / crit / unknown |
| health `ok` / `warning` / `critical` / `unknown` | Healthy / Warning / Critical / Unknown | ok / warn / crit / unknown |
| session_state `active` / `idle` / `disconnected` | Active / Idle / Disconnected | ok / warn / unknown |
| line_state `up` / `degraded` / `down` / `unknown` | Up / Degraded / Down / Unknown | ok / warn / crit / unknown |
| pair_state (exchange lines) `ok` / `degraded` / `backup` / `lost` / `unknown` | All lines up / Degraded / One line down / Connectivity lost / No data yet | ok / warn / warn / crit / unknown |
| exchange `market_open` true / false | Market open / Market closed | info / unknown (a fact, not a problem) |
| device_state `pending` | Pending approval | warn |

### Charts
- A single series uses `--chart-1` (= primary).
- Multi-series uses `--chart-1..5` in **fixed order, never cycled**:
  - light: `#2563EB`, `#0D9488`, `#7C3AED`, `#DB2777`, `#A16207`
  - dark: `#3B82F6`, `#0D9488`, `#8B5CF6`, `#DB2777`, `#B7791F`
  - Both sets pass the dataviz validator (lightness band, chroma, CVD ΔE ≥ 10, contrast ≥ 3:1 on the surface).
- One y-axis per chart, never dual-axis. Lines are 2 px. Every line/area chart gets a crosshair tooltip. With 2 or more series, show a legend. Text is never drawn in the series colour.
- Status colours are **not** used for chart series unless the series *is* a status.
- Gridlines use `--border`. Axis text uses `--text-subtle` at 12 px.

## 4. Typography
- **UI:** Inter (variable, self-hosted via `@fontsource-variable/inter`, so there's no Google CDN; the office LAN may lack internet).
- **Data:** JetBrains Mono (variable, self-hosted), used for IPs, MACs, hostnames, serials, ports and code.
- Numbers use `font-variant-numeric: tabular-nums` everywhere.

| Token | Size / line | Weight | Use |
|---|---|---|---|
| `--text-xs` | 12 / 16 | 500 | Badges, axis labels, meta (minimum size anywhere) |
| `--text-sm` | 13 / 18 | 400 | Table cells, dense lists |
| `--text-base` | 14 / 20 | 400 | Default UI text, inputs, buttons |
| `--text-md` | 16 / 24 | 500 | Card titles, dialog body |
| `--text-lg` | 18 / 26 | 600 | Section headers |
| `--text-xl` | 22 / 28 | 600 | Page title |
| `--text-2xl` | 30 / 36 | 600 | Stat tile numbers |

The base is 14 px, not 16, because this is a dense desktop admin tool. Nothing may go below 12 px. Headings use -0.01em tracking and body text uses normal tracking.

## 5. Space, size, shape
- **4 px grid.** `--space-1` 4, `-2` 8, `-3` 12, `-4` 16, `-5` 20, `-6` 24, `-8` 32, `-10` 40.
- **Radius:** `--radius-sm` 4 px (badges, inputs inside tables), `--radius-md` 6 px (buttons, inputs), `--radius-lg` 8 px (cards, dialogs). Nothing is pill-shaped except status dots.
- **Control heights:** 32 px default (`sm` 28, `lg` 40). Touch targets on mobile are at least 40 px.
- **Table row:** 36 px (compact) or 44 px (comfortable, via a density toggle).
- **Layout:**
  - Sidebar 232 px, which collapses to a 56 px icon rail below 1280 px and becomes a drawer below 768 px.
  - Top bar 52 px.
  - Page padding is 24 px (16 px on mobile). Content is full-width, and reading-width text blocks are capped at 72ch.
- **Breakpoints:** 640 / 768 / 1024 / 1280 / 1536. It must work at 375 px (read-only views) and be optimised for 1366–1920 px.
- **Elevation:**
  - Cards have a border and no shadow.
  - `--shadow-pop` (menus, popovers) is `0 4px 16px rgb(15 23 42 / .12)`.
  - `--shadow-dialog` is `0 12px 40px rgb(15 23 42 / .18)`. Dark mode uses the same shadows at a higher alpha, plus the border.

## 6. Motion
- Colour, background and opacity change in 120 ms (`ease-out`). Drawers and dialogs take 180 ms to enter and 120 ms to exit.
- No motion is used for decoration. Live numbers update in place with no count-up animation.
- `prefers-reduced-motion: reduce` sets all transitions to 0 ms.
- Loading uses skeletons (not spinners) for anything over 300 ms. Buttons show an inline spinner and are disabled while submitting.

## 7. Icons
- **lucide-react only**, 16 px in tables and buttons, 18 px in nav, stroke width 1.75. Icons go next to labels, never alone, except in icon buttons, which must have `aria-label` and a tooltip.
- **Device types:**

  | Type | Icon |
  |---|---|
  | pc | `Monitor` |
  | server | `Server` |
  | rdp_server | `ServerCog` |
  | rdp_client | `MonitorSmartphone` |
  | firewall | `ShieldCheck` |
  | switch | `Network` |
  | printer | `Printer` |
  | other / unknown | `HelpCircle` |

- **Areas:**

  | Area | Icon |
  |---|---|
  | Overview | `LayoutDashboard` |
  | Devices | `MonitorCheck` |
  | Pending | `Inbox` |
  | RDP sessions | `Users` |
  | Login history | `LogIn` |
  | Lines (exchange + internet) | `Cable`; exchange lines use `Landmark` |
  | Firewalls | `ShieldCheck` |
  | Networks | `Waypoints` |
  | Internet usage | `Globe` |
  | Locations | `MapPin` |
  | Staff | `UserCog` |
  | Audit log | `ScrollText` |
  | Agent updates | `PackageCheck` |
  | Settings | `Settings` |

## 8. Components (in `components/ui/`)
Each component has default, hover, focus-visible, active, disabled and loading states where they apply. Focus is always visible (`--ring`, 2 px, offset 2 px).

| Component | Spec |
|---|---|
| **Button** | Variants: `primary` (filled primary), `secondary` (surface + border-strong), `ghost` (transparent, hover surface-2), `danger` (crit text on surface, filled crit only inside confirm dialogs). Sizes sm/md/lg. Left icon optional. |
| **StatusBadge** | Dot (8 px) + label, on soft bg, `--text-xs` 500, radius-sm, 20 px high. Takes `kind` (ok/warn/crit/info/unknown) + label. Helpers map API enums → badge (§3). |
| **StatusDot** | Just the dot with `aria-label`, for very dense cells (the tooltip gives the label). |
| **StatTile** | Label (text-muted, xs uppercase 0.04em), big number (2xl tabular), optional "of N" in muted, optional sub-line of status counts as small badges. Clicking goes to a filtered list. There's no sparkline by default. |
| **Card** | surface, border, radius-lg, header 44 px with title (md) + optional actions, body padding 16. |
| **DataTable** | Sticky header on surface-2, 13 px, 36 px rows, zebra off, hover surface-2, selected surface-3 + left 2 px primary bar. Sortable headers use a chevron icon. Numeric columns are right-aligned. Mono columns for IP/host/serial. Empty and loading (skeleton rows) states. Paginates at 50 rows, or is virtualised above 200. |
| **Tree** (Branch → Room → Device) | 28 px rows, indent 16 px per level, chevron to expand, each node shows name + `online/total` in tabular text + a crit dot if anything is offline. Keyboard: arrows, Enter, Home/End. |
| **KeyValue list** | 2 columns, label in text-muted 13 px, value text 13 px (mono when technical). |
| **Tabs** | Underline style, 36 px, active = text + 2 px primary underline. |
| **Input / Select / Checkbox / Switch** | 32 px, surface-2 bg in dark, surface in light, border-strong, radius-md. Label always visible above; helper/error text below (crit text + icon). |
| **Dialog** | Max 480 px (form) / 640 px (details), radius-lg, shadow-dialog. The title names the action + target ("Retire HO-R1-PC05?"). |
| **Toast** | Bottom-right, 4 s, `role="status"`; errors persist until dismissed. |
| **FreshnessIndicator** | "Updated 12s ago" in text-subtle. It becomes a warn badge "Stale — 4m old" after 180 s, and has a manual refresh icon button. |
| **EmptyState** | Icon 24 px, title, one-sentence help, optional primary action. |
| **PermissionGate** | Hides actions the user can't do (no disabled-looking buttons for missing permissions). If a whole page isn't allowed, it shows an EmptyState saying "You don't have access to this page". |

## 9. Language & copy
- **All UI text is plain, simple English. No Hindi or Hinglish words anywhere in the product**: labels, help, errors, toasts, empty states and tooltips all follow this rule. (Hinglish is only for talking with the project owner, never for the software.)
- Labels are sentence case: "Pending devices", not "Pending Devices".
- Time is relative in tables ("5m ago") with the absolute time in a tooltip. Detail pages show the absolute time as `24 Sep 2026, 10:15`, in 24h IST (`Asia/Kolkata`).
- Bytes/bits use SI units: `12.4 Mbps`, `3.2 GB`.

## 10. Anti-patterns (don't)
- Traffic-light colours used for decoration, category colours that look like status, or red for anything that isn't a problem.
- Spinners on full pages, count-up number animations, or auto-rotating carousels.
- Placeholder-only labels, and icon-only buttons without a label.
- Hiding stale data freshness, or showing "0" when the true value is "unknown" (show "—").
- Raw hex/px in components (run the token validator).

## 11. Pre-delivery checklist
- [ ] Both themes checked; text contrast ≥ 4.5:1, UI marks ≥ 3:1
- [ ] Every status has a text label
- [ ] Keyboard: the tab order is logical, focus is always visible, and Esc closes dialogs/drawers
- [ ] Loading, empty, error and stale states exist for every data view
- [ ] Works at 375, 768, 1024, 1440, 1920 px
- [ ] `prefers-reduced-motion` respected
- [ ] No emoji icons; icon buttons have aria-label + tooltip
