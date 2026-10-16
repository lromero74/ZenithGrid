import type { SoftBlockPair } from './softBlock'

// Soft-block v2 house index: presentational derivatives of the existing
// by-pair payload (GET realized-pnl?by_pair=1). Mirror only — nothing here
// gates trading. Cohorts come from the backend `blocked` flag, never rank.

export type { SoftBlockPair }

/** Finite 30d PnL values only — a malformed payload entry must never poison
 *  an average or a sparkline into NaN. */
function finitePairs(pairs: SoftBlockPair[]): SoftBlockPair[] {
  return pairs.filter((p) => Number.isFinite(p.pnl_usd))
}

/** Equal-weighted composite: mean of per-pair 30d PnL. Null when empty —
 *  the view shows nothing rather than an invented baseline. */
export function houseComposite(pairs: SoftBlockPair[]): number | null {
  const usable = finitePairs(pairs)
  if (usable.length === 0) return null
  let sum = 0
  for (const p of usable) sum += p.pnl_usd
  return sum / usable.length
}

export interface HouseBreadth {
  green: number
  total: number
}

/** Share of pairs with strictly positive PnL. */
export function houseBreadth(pairs: SoftBlockPair[]): HouseBreadth {
  let green = 0
  for (const p of pairs) {
    if (p.pnl_usd > 0) green += 1
  }
  return { green, total: pairs.length }
}

export interface ProbationSpread {
  blockedAvg: number | null
  unblockedAvg: number | null
  /** blockedAvg minus unblockedAvg; null unless both cohorts are present. */
  spread: number | null
}

/** Gap between the blocked cohort's average and the unblocked average. */
export function probationSpread(pairs: SoftBlockPair[]): ProbationSpread {
  let blockedSum = 0
  let blockedCount = 0
  let openSum = 0
  let openCount = 0
  for (const p of finitePairs(pairs)) {
    if (p.blocked) {
      blockedSum += p.pnl_usd
      blockedCount += 1
    } else {
      openSum += p.pnl_usd
      openCount += 1
    }
  }
  const blockedAvg = blockedCount > 0 ? blockedSum / blockedCount : null
  const unblockedAvg = openCount > 0 ? openSum / openCount : null
  return {
    blockedAvg,
    unblockedAvg,
    spread: blockedAvg !== null && unblockedAvg !== null ? blockedAvg - unblockedAvg : null,
  }
}

/** Cumulative best-first series for the index sparkline. Orders a copy by
 *  pnl descending so the line answers "is my market up" at a glance. */
export function houseIndexSeries(pairs: SoftBlockPair[]): number[] {
  const ordered = finitePairs(pairs).sort((a, b) => b.pnl_usd - a.pnl_usd)
  const out: number[] = []
  let running = 0
  for (const p of ordered) {
    running += p.pnl_usd
    out.push(running)
  }
  return out
}
