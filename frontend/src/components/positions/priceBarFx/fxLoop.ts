/**
 * One shared requestAnimationFrame loop for every price-bar canvas.
 * Paused while the tab is hidden; only visible instances run; at most
 * MAX_ANIMATED animate (highest priority first), the rest keep a still frame.
 */
import { SIM_STEP_HZ } from './sim'

export const MAX_ANIMATED = 12

export interface FxInstance {
  /** Whether the card is on screen (IntersectionObserver). */
  visible: boolean
  priority(): number
  /** Draw a frame; animate=false repaints without advancing the simulation. */
  render(nowMs: number, animate: boolean): void
}

const instances = new Set<FxInstance>()
let rafId: number | null = null
let lastTick = 0

/** Pick which instances animate this tick: visible only, top-N by priority. */
export function selectAnimated(list: readonly FxInstance[], cap: number = MAX_ANIMATED): FxInstance[] {
  return list
    .filter((i) => i.visible)
    .sort((a, b) => b.priority() - a.priority())
    .slice(0, cap)
}

function tick(now: number): void {
  rafId = null
  if (document.hidden || instances.size === 0) return
  rafId = requestAnimationFrame(tick)
  if (now - lastTick < 1000 / SIM_STEP_HZ - 1) return
  lastTick = now
  const animated = new Set(selectAnimated([...instances]))
  for (const inst of animated) inst.render(now, true)
}

function ensureRunning(): void {
  if (rafId === null && !document.hidden && instances.size > 0) {
    rafId = requestAnimationFrame(tick)
  }
}

function onVisibility(): void {
  if (document.hidden) {
    if (rafId !== null) cancelAnimationFrame(rafId)
    rafId = null
  } else {
    ensureRunning()
  }
}

export function registerFxInstance(inst: FxInstance): () => void {
  if (instances.size === 0) document.addEventListener('visibilitychange', onVisibility)
  instances.add(inst)
  ensureRunning()
  return () => {
    instances.delete(inst)
    if (instances.size === 0) {
      document.removeEventListener('visibilitychange', onVisibility)
      if (rafId !== null) cancelAnimationFrame(rafId)
      rafId = null
    }
  }
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}
