/**
 * Per-bar "personality": a stable seed per deal nudges every procedural knob a
 * little (inside tight bounds, so the approved look is varied, never replaced).
 * Pure and deterministic: the same deal always grows the same icicles, while two
 * deals at the same depth do not look like clones.
 */

function mulberry32(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/** Stable positive integer seed from a deal id (number) or any string (e.g. a product id). */
export function seedFromId(id: number | string | null | undefined): number {
  if (typeof id === 'number' && Number.isFinite(id)) return (Math.abs(Math.floor(id)) % 2147483647) + 1
  if (typeof id === 'string' && id.length > 0) {
    let h = 2166136261
    for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619)
    return ((h >>> 0) % 2147483647) + 1
  }
  return 5
}

export interface Personality {
  /** phase / offset of the shimmer + flame noise so bars do not pulse in lockstep */
  phase: number
  noiseOff: number
  /** multipliers on icicle presence / length and frost height */
  icicleDensity: number
  icicleLen: number
  frostBias: number
  /** how sharply coldness concentrates toward the price tip */
  tipExp: number
  crackCount: number
  /** start of each crack as a 0..1 fraction of the left 40% of the fill */
  crackAt: number[]
  crackLen: number
  /** fire: horizontal flame-tongue spacing (noise x-scale), how fast flames cool (height), ember rate */
  tongueScale: number
  coolMul: number
  emberMul: number
  /** fire: two hot spots along the bar (position 0..1 of the fill, extra heat, relative width) */
  hotSpots: { at: number; amp: number; width: number }[]
}

const between = (r: () => number, lo: number, hi: number): number => lo + (hi - lo) * r()

const cache = new Map<number, Personality>()

export function personalityFor(seed: number): Personality {
  const hit = cache.get(seed)
  if (hit) return hit
  const r = mulberry32(seed * 2654435761)
  const crackCount = 1 + Math.floor(r() * 3)
  const p: Personality = {
    phase: between(r, 0, Math.PI * 2),
    noiseOff: between(r, 0, 50),
    icicleDensity: between(r, 0.7, 1.35),
    icicleLen: between(r, 0.75, 1.3),
    frostBias: between(r, 0.7, 1.3),
    tipExp: between(r, 1.8, 2.8),
    crackCount,
    crackAt: Array.from({ length: crackCount }, () => r()),
    crackLen: 4 + Math.floor(r() * 5),
    tongueScale: between(r, 0.25, 0.5),
    coolMul: between(r, 0.85, 1.2),
    emberMul: between(r, 0.6, 1.5),
    hotSpots: [0, 1].map(() => ({ at: r(), amp: between(r, 0.12, 0.35), width: between(r, 0.08, 0.2) })),
  }
  if (cache.size > 2000) cache.clear()
  cache.set(seed, p)
  return p
}
