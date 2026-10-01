# Orbit project documents

These are living documents. They are updated every time a piece of work is completed, so anyone, in any session, can see where the project stands and carry on.

| File | What it answers |
|---|---|
| [OVERVIEW.md](OVERVIEW.md) | What Orbit is, why it exists, the office it runs in, and how the parts fit together |
| [PHASES.md](PHASES.md) | The phase plan agreed with management, and the status of each phase |
| [PROGRESS.md](PROGRESS.md) | Every requirement with its status, what's being worked on, what's next, what's blocked, and a dated log of completed work |
| [DECISIONS.md](DECISIONS.md) | Important decisions, and why they were made |
| [REPO-MAP.md](REPO-MAP.md) | The folder tree, and what lives where |
| [COORDINATION.md](COORDINATION.md) | The board every session and helper reads first: who does what, the live lock, file claims, what is true on the live system now, the queue of live steps |
| [HANDOFF-PHASE2.md](HANDOFF-PHASE2.md) | The Phase 1 → Phase 2 handoff (2026-09-28): how we work, the command cheat sheet, the Phase 1 items and the Phase 2 plan, with their status |
| [BEFORE-ROLLOUT.md](BEFORE-ROLLOUT.md) | Shortcuts taken for testing (simple passwords, test VM…) that must be changed before the rollout |
| [PHASE3-PLAN.md](PHASE3-PLAN.md) | Phase 3 (restrictions) plan draft for the user's choice (2026-10-01): which blocks, how, safety, estimate |
| [../security-review.md](../security-review.md) | How safe the dashboard, the network and the PCs are: what is protected, what was fixed, what is left (review of 2026-09-28) |

**Start a new session here:** read `COORDINATION.md`, then `PROGRESS.md` → "Right now" and "Next steps", then `CLAUDE.md` in the repo root, which holds the full working context. `HANDOFF-PHASE2.md` has the working rules and the command cheat sheet.

## Update rule
When something is finished:
1. Update **PROGRESS.md**: the requirement status, "Right now", "Next steps", and a new line in the log with the date.
2. Update **PHASES.md** if a phase's status changed.
3. Add to **DECISIONS.md** if a real choice was made (what, why, and the alternatives).
4. Update **REPO-MAP.md** if folders or important files were added or moved.
5. Add a row to **BEFORE-ROLLOUT.md** if a shortcut was taken for testing (no secrets in it).
6. Commit the docs with the work, and push.
