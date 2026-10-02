/**
 * Pure ramps that turn a deal's numbers into continuous 0..1 effect strengths.
 * No hard thresholds: every stage blends into the next with a smoothstep.
 */

export function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v
}

export function smoothstep(a: number, b: number, x: number): number {
  const t = clamp((x - a) / (b - a), 0, 1)
  return t * t * (3 - 2 * t)
}

/**
 * Likely profit as a multiple of the bot's minimum profit target.
 * Loss, no target, or non-finite input all yield 0 (no glow, no fire).
 */
export function profitMultiple(profitPct: number, minTargetPct: number): number {
  if (!Number.isFinite(profitPct) || !Number.isFinite(minTargetPct)) return 0
  if (minTargetPct <= 0 || profitPct <= 0) return 0
  return profitPct / minTargetPct
}

// The mockup scrubs p in 0..1 where p * 4 is the multiple of the target.
const toP = (multiple: number): number => multiple / 4

/** Glow ramps in below 1x the target (0.48x start, fully on by ~1.1x). */
export function glowRamp(multiple: number): number {
  return smoothstep(0.12, 0.28, toP(multiple))
}

/** Fire fades in from ~1.7x to 2.5x the target; the glow keeps pulsing under it. */
export function fireRamp(multiple: number): number {
  return smoothstep(0.42, 0.62, toP(multiple))
}

/** The Heat slider's default; at this value the flames follow the approved mockup curve exactly. */
export const HEAT_SLIDER_DEFAULT = 70

/** 0..1 flame vigour (approved mockup): 0.25 as the fire lights, 1 at 4x the target. */
export function heatRamp(multiple: number): number {
  return clamp(0.25 + ((toP(multiple) - 0.45) / 0.55) * 0.75, 0.05, 1)
}

/**
 * Where the last safety order drawn on the bar sits on the 0..1 depth scale
 * (the approved mockup puts SO3 at 0.85; a full freeze is just past it).
 */
export const LAST_SO_DEPTH = 0.85

/**
 * Loss depth against the safety-order ladder AS DRAWN: 0 at cost basis,
 * LAST_SO_DEPTH at the lowest VISIBLE safety-order price, 1 just past it.
 * Hidden far-off levels must not stretch the scale (the bar itself does not
 * draw them). Gains and a degenerate ladder give 0.
 */
export function iceDepth(entry: number, current: number, lowestVisibleSoPrice: number): number {
  if (![entry, current, lowestVisibleSoPrice].every(Number.isFinite)) return 0
  const span = entry - lowestVisibleSoPrice
  if (span <= 0 || current >= entry) return 0
  return clamp((LAST_SO_DEPTH * (entry - current)) / span, 0, 1)
}

/** How far the loss base has cross-faded from red into ice (0 = red, 1 = ice). */
export function iceMix(depth: number): number {
  return smoothstep(0, 0.22, depth)
}

export interface FxIntensities {
  loss: boolean
  glow: number
  fire: number
  heat: number
  depth: number
}

/** Everything the canvas needs, from a deal's profit multiple / loss depth. */
export function intensities(
  isProfit: boolean,
  multiple: number,
  depth: number,
  glowAllowed: boolean,
  /** Heat slider / HEAT_SLIDER_DEFAULT: 1 = approved curve, >1 hotter, <1 cooler. */
  heatScale = 1,
): FxIntensities {
  if (!isProfit) {
    return { loss: true, glow: 0, fire: 0, heat: 0, depth: clamp(depth, 0, 1) }
  }
  return {
    loss: false,
    glow: glowAllowed ? glowRamp(multiple) : 0,
    fire: fireRamp(multiple),
    heat: clamp(heatRamp(multiple) * heatScale, 0.05, 1),
    depth: 0,
  }
}

/** True when there is anything to paint over the classic fill. */
export function isVisuallyActive(i: FxIntensities): boolean {
  return i.loss ? i.depth > 0.01 : i.fire > 0.01 || i.glow > 0.01
}

/** Higher = more worth animating when the page hits the animated-instance cap. */
export function priorityOf(i: FxIntensities): number {
  return i.loss ? i.depth : i.fire + i.glow * 0.25
}
