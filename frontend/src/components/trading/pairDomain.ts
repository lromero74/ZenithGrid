/**
 * Symmetric per-currency axis helpers for the PnL by-pair chart, extracted
 * verbatim from PnLChart.tsx (file-size ratchet: src/test/fileSizes.test.ts).
 *
 * Each currency gets its own symmetric range so zero occupies the same
 * vertical position on both axes, even when their PnL distributions differ.
 */

export type PairDomain = [number, number]

export const pairDomain = (values: number[]): PairDomain => {
  const extent = values.reduce((max, value) => Number.isFinite(value) ? Math.max(max, Math.abs(value)) : max, 0)
  const limit = extent || 1
  return [-limit, limit]
}

export const pairTicks = ([min, max]: PairDomain): number[] => [min, min / 2, 0, max / 2, max]
