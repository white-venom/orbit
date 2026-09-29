import { describe, expect, it, vi } from 'vitest'
import { isStepUpCancelled, StepUpGate, StepUpStore, STEP_UP_CANCELLED } from './step-up'

describe('step-up store', () => {
  it('opens one request at a time and tells the dialog', async () => {
    const store = new StepUpStore()
    const seen: (number | null)[] = []
    const off = store.subscribe(() => seen.push(store.snapshot()))
    expect(store.snapshot()).toBeNull()
    const first = store.open()
    const id1 = store.snapshot()
    expect(id1).not.toBeNull()
    store.close(true)
    await expect(first).resolves.toBe(true)
    expect(store.snapshot()).toBeNull()

    const second = store.open()
    expect(store.snapshot()).not.toBe(id1) // a new id: the dialog starts empty again
    const third = store.open() // replaces the open one, which counts as cancelled
    await expect(second).resolves.toBe(false)
    store.close(false)
    await expect(third).resolves.toBe(false)
    store.close(true) // nothing open: no effect
    off()
    expect(seen.filter((x) => x === null)).toHaveLength(2)
  })
})

class FakeError extends Error {
  constructor(public code: string) {
    super(code)
  }
}
const needs = (e: unknown) => e instanceof FakeError && e.code === 'step_up_required'
const cancelled = () => new FakeError(STEP_UP_CANCELLED)

/** A request that fails with step_up_required until `granted.value` is true. */
function action(granted: { value: boolean }, result = 'ok') {
  return vi.fn(async () => {
    if (!granted.value) throw new FakeError('step_up_required')
    return result
  })
}

/** A prompt the test answers by hand. */
function manualPrompt() {
  const answers: ((ok: boolean) => void)[] = []
  const prompt = vi.fn(() => new Promise<boolean>((resolve) => answers.push(resolve)))
  return { prompt, answer: (ok: boolean) => answers.shift()?.(ok) }
}

describe('step-up gate', () => {
  it('passes through requests that need no confirmation, and other errors', async () => {
    const prompt = vi.fn(async () => true)
    const gate = new StepUpGate(prompt)
    await expect(gate.run(async () => 42, needs, cancelled)).resolves.toBe(42)
    await expect(gate.run(async () => Promise.reject(new FakeError('forbidden')), needs, cancelled)).rejects.toMatchObject({
      code: 'forbidden',
    })
    expect(prompt).not.toHaveBeenCalled()
  })

  it('asks once, then sends the request again once', async () => {
    const granted = { value: false }
    const gate = new StepUpGate(async () => {
      granted.value = true
      return true
    })
    const send = action(granted)
    await expect(gate.run(send, needs, cancelled)).resolves.toBe('ok')
    expect(send).toHaveBeenCalledTimes(2)
  })

  it('does not loop when the retry still needs a confirmation', async () => {
    const granted = { value: false }
    const prompt = vi.fn(async () => true) // "confirmed", but the server still says no (e.g. the cookie was blocked)
    const gate = new StepUpGate(prompt)
    const send = action(granted)
    await expect(gate.run(send, needs, cancelled)).rejects.toMatchObject({ code: 'step_up_required' })
    expect(send).toHaveBeenCalledTimes(2)
    expect(prompt).toHaveBeenCalledTimes(1)
  })

  it('cancel rejects with a clear error and sends nothing again', async () => {
    const gate = new StepUpGate(async () => false)
    const send = action({ value: false })
    const err = await gate.run(send, needs, cancelled).catch((e: unknown) => e)
    expect(isStepUpCancelled(err)).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
  })

  it('a prompt that throws counts as cancel', async () => {
    const gate = new StepUpGate(() => Promise.reject(new Error('dialog failed to load')))
    await expect(gate.run(action({ value: false }), needs, cancelled)).rejects.toMatchObject({ code: STEP_UP_CANCELLED })
  })

  it('parallel requests share one dialog and are all sent again', async () => {
    const granted = { value: false }
    const { prompt, answer } = manualPrompt()
    const gate = new StepUpGate(prompt)
    const a = action(granted, 'a')
    const b = action(granted, 'b')
    const c = action(granted, 'c')
    const all = Promise.all([gate.run(a, needs, cancelled), gate.run(b, needs, cancelled), gate.run(c, needs, cancelled)])
    await vi.waitFor(() => expect(prompt).toHaveBeenCalledTimes(1))
    granted.value = true
    answer(true)
    await expect(all).resolves.toEqual(['a', 'b', 'c'])
    expect(prompt).toHaveBeenCalledTimes(1)
    for (const f of [a, b, c]) expect(f).toHaveBeenCalledTimes(2)
  })

  it('parallel requests all reject when the shared dialog is cancelled', async () => {
    const { prompt, answer } = manualPrompt()
    const gate = new StepUpGate(prompt)
    const runs = [1, 2].map(() => gate.run(action({ value: false }), needs, cancelled).catch((e: unknown) => e))
    await vi.waitFor(() => expect(prompt).toHaveBeenCalledTimes(1))
    answer(false)
    const errors = await Promise.all(runs)
    expect(errors.every(isStepUpCancelled)).toBe(true)
    expect(prompt).toHaveBeenCalledTimes(1)
  })

  it('a request answered after another one confirmed is resent without a second dialog', async () => {
    const granted = { value: false }
    const { prompt, answer } = manualPrompt()
    const gate = new StepUpGate(prompt)
    // The slow request leaves before the confirmation, and its 403 arrives after it.
    let releaseSlow: () => void = () => {}
    const slowGate = new Promise<void>((r) => (releaseSlow = r))
    let slowCalls = 0
    const slow = vi.fn(async () => {
      slowCalls++
      if (slowCalls === 1) {
        await slowGate
        throw new FakeError('step_up_required')
      }
      return 'slow'
    })
    const slowRun = gate.run(slow, needs, cancelled)
    const fast = gate.run(action(granted, 'fast'), needs, cancelled)
    await vi.waitFor(() => expect(prompt).toHaveBeenCalledTimes(1))
    granted.value = true
    answer(true)
    await expect(fast).resolves.toBe('fast')
    releaseSlow()
    await expect(slowRun).resolves.toBe('slow')
    expect(prompt).toHaveBeenCalledTimes(1)
  })

  it('asks again for a later action once the first confirmation is used up', async () => {
    const granted = { value: false }
    const prompt = vi.fn(async () => {
      granted.value = true
      return true
    })
    const gate = new StepUpGate(prompt)
    await gate.run(action(granted), needs, cancelled)
    granted.value = false // the 5 minutes are over
    await gate.run(action(granted), needs, cancelled)
    expect(prompt).toHaveBeenCalledTimes(2)
  })
})
