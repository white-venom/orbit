// "Confirm it's you" (step-up) for sensitive actions. The backend answers 403 {code: "step_up_required"} when an
// action needs a fresh confirmation; lib/api.ts then asks once (one shared dialog, however many requests are
// waiting) and sends each waiting request again, once. This file is the queue logic, without React or fetch.

export const STEP_UP_REQUIRED = 'step_up_required'
export const STEP_UP_CANCELLED = 'step_up_cancelled'
export const STEP_UP_CANCELLED_MESSAGE = "Not done: you closed the \"Confirm it's you\" window."

/** Shows the confirmation dialog; resolves true once confirmed, false when the user cancels. */
export type StepUpPrompt = () => Promise<boolean>

export class StepUpGate {
  private pending: Promise<boolean> | null = null
  /** Counts successful confirmations, so a request sent before one finished is simply sent again. */
  private confirmations = 0

  constructor(private readonly prompt: StepUpPrompt) {}

  /** One prompt at a time: callers that arrive while it is open share its answer. */
  confirm(): Promise<boolean> {
    if (!this.pending) {
      this.pending = this.prompt()
        .catch(() => false)
        .then((ok) => {
          if (ok) this.confirmations++
          this.pending = null
          return ok
        })
    }
    return this.pending
  }

  /**
   * Runs `send`. When it fails because a confirmation is needed, asks (or joins the open prompt) and sends it once
   * more. A request that went out before another request's confirmation finished is resent without asking again.
   * Cancel → rejects with `cancelled()`. Any other error is passed through untouched.
   */
  async run<T>(send: () => Promise<T>, needsStepUp: (e: unknown) => boolean, cancelled: () => Error): Promise<T> {
    const seen = this.confirmations
    try {
      return await send()
    } catch (e) {
      if (!needsStepUp(e)) throw e
      const alreadyConfirmed = this.confirmations !== seen
      if (!alreadyConfirmed && !(await this.confirm())) throw cancelled()
      return send()
    }
  }
}

/** True for the error an action gets when the user closed the confirmation dialog (pages can stay quiet). */
export function isStepUpCancelled(e: unknown): boolean {
  return typeof e === 'object' && e !== null && (e as { code?: unknown }).code === STEP_UP_CANCELLED
}

/**
 * The one open confirmation request, shared by whoever shows the dialog (components/step-up-dialog.tsx) and
 * whoever asks (lib/api.ts). `open()` resolves when the dialog calls `close()`.
 */
export class StepUpStore {
  private current: { id: number; resolve: (ok: boolean) => void } | null = null
  private nextId = 1
  private listeners = new Set<() => void>()

  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => {
      this.listeners.delete(fn)
    }
  }

  /** The open request's id (a new id per request, so the dialog starts empty each time), or null. */
  snapshot = (): number | null => this.current?.id ?? null

  open(): Promise<boolean> {
    if (this.current) this.current.resolve(false) // never two at once (the gate already prevents it)
    return new Promise<boolean>((resolve) => {
      this.current = { id: this.nextId++, resolve }
      this.emit()
    })
  }

  close(ok: boolean) {
    const cur = this.current
    if (!cur) return
    this.current = null
    cur.resolve(ok)
    this.emit()
  }

  private emit() {
    for (const fn of this.listeners) fn()
  }
}

export const stepUpStore = new StepUpStore()
