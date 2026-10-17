import { describe, expect, test } from 'vitest'
import {
  SOFT_BLOCK_PLOT_MARGIN_LEFT,
  SOFT_BLOCK_PLOT_MARGIN_RIGHT,
  blockedProductIds,
  clientXToFrac,
  flaggedBoundaryFrac,
  flaggedProductIds,
  handleFracToN,
  handleLeftPx,
  isPairBlocked,
  nToHandleFrac,
  softBlockReason,
  type SoftBlockPair,
} from './softBlock'

const pairs: SoftBlockPair[] = [
  { product_id: 'BEST-USD', pnl_usd: 10, rank: 4, blocked: false },
  { product_id: 'MID-USD', pnl_usd: -5, rank: 3, blocked: false },
  { product_id: 'WORSE-USD', pnl_usd: -50, rank: 2, blocked: true },
  { product_id: 'WORST-USD', pnl_usd: -120.5, rank: 1, blocked: true },
]

describe('handleFracToN', () => {
  test('far left blocks everything, far right blocks nothing', () => {
    expect(handleFracToN(0, 4)).toBe(4)
    expect(handleFracToN(1, 4)).toBe(0)
  })
  test('snaps to nearest bar boundary', () => {
    // frac 0.625 * 4 = 2.5 -> rounds up -> 3 -> N = 4 - 3 = 1 (ties snap right)
    expect(handleFracToN(0.625, 4)).toBe(1)
    expect(handleFracToN(0.2, 5)).toBe(4)
  })
  test('clamps outside 0..K', () => {
    expect(handleFracToN(-0.5, 4)).toBe(4)
    expect(handleFracToN(1.5, 4)).toBe(0)
  })
  test('empty chart yields 0', () => {
    expect(handleFracToN(0.5, 0)).toBe(0)
  })
})

describe('nToHandleFrac', () => {
  test('N=0 sits at far right, N=K at far left', () => {
    expect(nToHandleFrac(0, 4)).toBe(1)
    expect(nToHandleFrac(4, 4)).toBe(0)
  })
  test('midpoint maps linearly', () => {
    expect(nToHandleFrac(2, 4)).toBe(0.5)
  })
  test('clamps outside 0..K', () => {
    expect(nToHandleFrac(9, 4)).toBe(0)
    expect(nToHandleFrac(-3, 4)).toBe(1)
  })
  test('round-trips with handleFracToN', () => {
    for (let n = 0; n <= 6; n++) {
      expect(handleFracToN(nToHandleFrac(n, 6), 6)).toBe(n)
    }
  })
})

describe('flaggedBoundaryFrac', () => {
  test('coherent set matches the N/k line', () => {
    // 4 bars, worst 2 flagged at the right: line at (4-2)/4.
    expect(flaggedBoundaryFrac([false, false, true, true], 2)).toBe(0.5)
  })
  test('scattered flags sit the line at the leftmost flagged bar', () => {
    // Dust tie sorted the flagged bar left of the N/k boundary.
    expect(flaggedBoundaryFrac([true, false, false], 1)).toBe(0)
    expect(flaggedBoundaryFrac([false, true, false, false], 1)).toBe(0.25)
  })
  test('nothing flagged parks at the N/k fallback (right edge for N=0)', () => {
    expect(flaggedBoundaryFrac([false, false, false], 1)).toBeCloseTo(2 / 3)
    expect(flaggedBoundaryFrac([], 0)).toBe(1)
  })
})

describe('blockedProductIds / isPairBlocked', () => {
  test('disabled or N=0 blocks nothing', () => {
    expect(blockedProductIds(pairs, 2, false).size).toBe(0)
    expect(blockedProductIds(pairs, 0, true).size).toBe(0)
  })
  test('worst N ranks are blocked (rank 1 = worst)', () => {
    const blocked = blockedProductIds(pairs, 2, true)
    expect(blocked).toEqual(new Set(['WORST-USD', 'WORSE-USD']))
  })
  test('N larger than ranked set blocks all ranked pairs', () => {
    expect(blockedProductIds(pairs, 99, true).size).toBe(4)
  })
  test('unranked pairs are never blocked', () => {
    expect(isPairBlocked('NEVER-TRADED-USD', pairs, 99, true)).toBe(false)
  })
  test('derives block from rank, not the server boolean alone', () => {
    // Draft N=1 during a drag previews only the single worst pair,
    // even though the server snapshot still flags two.
    expect(isPairBlocked('WORSE-USD', pairs, 1, true)).toBe(false)
    expect(isPairBlocked('WORST-USD', pairs, 1, true)).toBe(true)
  })
})

describe('flaggedProductIds (backend flag is the display authority)', () => {
  // Flags deliberately disagree with rank<=n: the backend wins.
  const divergent: SoftBlockPair[] = [
    { product_id: 'FLAG-OUT', pnl_usd: -1, rank: 5, blocked: true },
    { product_id: 'UNFLAG-IN', pnl_usd: -50, rank: 1, blocked: false },
    { product_id: 'MID-USD', pnl_usd: 10, rank: 2, blocked: false },
  ]
  test('flagged-but-rank-outside-N still shades (backend wins)', () => {
    expect(flaggedProductIds(divergent, true)).toEqual(new Set(['FLAG-OUT']))
  })
  test('unflagged never shades even if rank<=n', () => {
    const flagged = flaggedProductIds(divergent, true)
    expect(flagged.has('UNFLAG-IN')).toBe(false)
    expect(flagged.has('MID-USD')).toBe(false)
  })
  test('disabled or empty hides all flags', () => {
    expect(flaggedProductIds(divergent, false).size).toBe(0)
    expect(flaggedProductIds([], true).size).toBe(0)
  })
})

describe('softBlockReason', () => {
  test('shows rank, loss, window, scope, and new-deals-only', () => {
    const text = softBlockReason(
      { product_id: 'WORST-USD', pnl_usd: -120.5, rank: 1, blocked: true },
      4,
      30,
    )
    expect(text).toMatch(/#1 of 4/)
    expect(text).toMatch(/-\$120\.50/)
    expect(text).toMatch(/30d/)
    expect(text).toMatch(/account/i)
    expect(text).toMatch(/new deals only/i)
    expect(text).toMatch(/open deals unaffected/i)
  })
  test('never uses banned copy', () => {
    const text = softBlockReason(
      { product_id: 'WORST-USD', pnl_usd: -1, rank: 1, blocked: true },
      4,
      30,
    ).toLowerCase()
    expect(text).not.toMatch(/banned/)
    expect(text).not.toMatch(/cannot be traded/)
    expect(text).not.toMatch(/ai recommends/)
  })
})

describe('handleLeftPx / clientXToFrac (measured plot geometry)', () => {
  const geom = { left: 80, width: 430 }
  test('frac endpoints land exactly on the plot edges', () => {
    expect(handleLeftPx(1, geom)).toBe(510)
    expect(handleLeftPx(0, geom)).toBe(80)
  })
  test('frac clamps inside the plot area', () => {
    expect(handleLeftPx(1.5, geom)).toBe(510)
    expect(handleLeftPx(-0.5, geom)).toBe(80)
  })
  test('clientX round-trips through handleLeftPx', () => {
    expect(clientXToFrac(510, 0, geom)).toBe(1)
    expect(clientXToFrac(80, 0, geom)).toBe(0)
    expect(clientXToFrac(0, 0, { left: 0, width: 0 })).toBe(1)
  })
})

describe('plot margins', () => {
  test('match the by-pair BarChart margins', () => {
    expect(SOFT_BLOCK_PLOT_MARGIN_LEFT).toBe(20)
    expect(SOFT_BLOCK_PLOT_MARGIN_RIGHT).toBe(30)
  })
})
