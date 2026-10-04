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
 * Profit multiple against the backend's take-profit gate price (net of fees): 0 until the
 * price is at/over the gate, then (current - entry) / (gate - entry), i.e. 1 at the gate and
 * 2 at twice the fee-adjusted target profit. A missing or
 * degenerate gate (null, shorts, no fills) fails closed to 0 - no glow, no fire.
 */
export function profitMultiple(current: number, entry: number, gatePrice: number | null | undefined): number {
  if (gatePrice == null || ![current, entry, gatePrice].every(Number.isFinite)) return 0
  if (entry <= 0 || gatePrice <= entry || current < gatePrice) return 0
  // In the bag: same scale as before the gate existed (profit / net target distance), so +2x the
  // fee-adjusted target burns like it always did; below the gate nothing shows.
  return (current - entry) / (gatePrice - entry)
}

// The mockup scrubs p in 0..1 where p * 4 is the multiple of the target.
const toP = (multiple: number): number => multiple / 4

/** Glow ramps in below 1x the target (0.48x start, fully on by ~1.1x). */
export function glowRamp(multiple: number): number {
  return smoothstep(0.12, 0.28, toP(multiple))
}

/** Fire strength from its progress 0..1 (gate price -> the configured full-fire point). */
export function fireRamp(progress: number): number {
  return smoothstep(0, 1, progress)
}

export interface FireScale {
  mode: 'target' | 'atr'
  /** target mode: full fire at entry + target * (gate - entry), i.e. a multiple of the gate distance */
  target: number
  /** ATR mode: full fire at gate + atrMultiple * ATR */
  atrMultiple: number
}

/**
 * Fire progress 0..1: 0 at/below the gate price, 1 at the configured full-fire point. The single
 * authority for where fire is full; ATR mode falls back to target mode when ATR is unknown.
 */
export function fireProgress(
  current: number,
  entry: number,
  gatePrice: number | null | undefined,
  scale: FireScale,
  atr: number | null | undefined,
): number {
  if (gatePrice == null || ![current, entry, gatePrice].every(Number.isFinite)) return 0
  if (entry <= 0 || gatePrice <= entry || current <= gatePrice) return 0
  const useAtr = scale.mode === 'atr' && atr != null && Number.isFinite(atr) && atr > 0
  const full = useAtr ? gatePrice + scale.atrMultiple * (atr as number) : entry + scale.target * (gatePrice - entry)
  if (!(full > gatePrice)) return 1
  return clamp((current - gatePrice) / (full - gatePrice), 0, 1)
}

/** The Heat slider's default; at this value the flames follow the approved mockup curve exactly. */
export const HEAT_SLIDER_DEFAULT = 70

/** 0..1 flame vigour (approved mockup): 0.25 as the fire lights, 1 at 4x the target. */
export function heatRamp(multiple: number): number {
  return clamp(0.25 + ((toP(multiple) - 0.45) / 0.55) * 0.75, 0.05, 1)
}

/**
 * Loss depth against the CURRENT average cost basis: lossPct / fullFreezePct,
 * clamped to 0..1. A fill that lowers the basis therefore thaws the bar.
 * Gains, garbage and a non-positive basis/setting give 0.
 */
export function iceDepth(avgCost: number, current: number, fullFreezePct: number): number {
  if (![avgCost, current, fullFreezePct].every(Number.isFinite)) return 0
  if (avgCost <= 0 || fullFreezePct <= 0 || current >= avgCost) return 0
  const lossPct = ((avgCost - current) / avgCost) * 100
  return clamp(lossPct / fullFreezePct, 0, 1)
}

/** ATR-scaled depth: (avgCost - price) / (atrMultiple * ATR), clamped to 0..1. */
export function iceDepthAtr(avgCost: number, current: number, atr: number, atrMultiple: number): number {
  if (![avgCost, current, atr, atrMultiple].every(Number.isFinite)) return 0
  if (atr <= 0 || atrMultiple <= 0 || current >= avgCost) return 0
  return clamp((avgCost - current) / (atrMultiple * atr), 0, 1)
}

/** The configured freeze scale: ATR multiple when chosen AND an ATR is known, else percent loss. */
export function freezeDepth(
  avgCost: number,
  current: number,
  scale: { mode: 'percent' | 'atr'; pct: number; atrMultiple: number },
  atr: number | null | undefined,
): number {
  if (scale.mode === 'atr' && atr != null && Number.isFinite(atr) && atr > 0) {
    return iceDepthAtr(avgCost, current, atr, scale.atrMultiple)
  }
  return iceDepth(avgCost, current, scale.pct)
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
  /** Fire progress 0..1 from fireProgress(). */
  fireProgress: number,
  /** Heat slider / HEAT_SLIDER_DEFAULT: 1 = approved curve, >1 hotter, <1 cooler. */
  heatScale = 1,
): FxIntensities {
  if (!isProfit) {
    return { loss: true, glow: 0, fire: 0, heat: 0, depth: clamp(depth, 0, 1) }
  }
  return {
    loss: false,
    glow: glowRamp(multiple),
    fire: fireRamp(fireProgress),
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
