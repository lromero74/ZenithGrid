import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'

// The no-new-fetch guarantee lives in the PnLChart wiring test (it asserts
// the fired URLs); this file covers rendering only — a throwing endpoint
// mock here could never fail because the component imports no API module.
import { HouseIndex } from './HouseIndex'
import type { SoftBlockPair } from './softBlock'

const pairs: SoftBlockPair[] = [
  { product_id: 'BEST-USD', pnl_usd: 10, rank: 4, blocked: false },
  { product_id: 'MID-USD', pnl_usd: -5, rank: 3, blocked: false },
  { product_id: 'WORSE-USD', pnl_usd: -50, rank: 2, blocked: true },
  { product_id: 'WORST-USD', pnl_usd: -120.5, rank: 1, blocked: true },
]

describe('HouseIndex', () => {
  test('renders sparkline plus breadth and spread readouts from a canned payload', () => {
    const { container } = render(<HouseIndex pairs={pairs} />)
    // Index sparkline (cumulative best-first series as an SVG polyline).
    const spark = container.querySelector('[data-testid="house-index-sparkline"]')
    expect(spark).not.toBeNull()
    expect(spark?.getAttribute('points')?.split(' ').length).toBe(pairs.length)
    // Breadth readout.
    expect(screen.getByText(/1 of 4 green/)).toBeTruthy()
    // Probation spread readout (blocked avg vs unblocked avg).
    expect(screen.getByText(/blocked cohort/)).toBeTruthy()
    // Honest copy: your pairs, never "the market".
    expect(screen.getByText(/your pairs/)).toBeTruthy()
    expect(container.textContent).not.toMatch(/the market/i)
  })

  test('renders nothing on an empty payload (no invented baseline)', () => {
    const { container } = render(<HouseIndex pairs={[]} />)
    expect(container.firstChild).toBeNull()
  })

  test('single-cohort payload omits the spread instead of inventing it', () => {
    const { container } = render(
      <HouseIndex
        pairs={[{ product_id: 'A-USD', pnl_usd: -1, rank: 1, blocked: true }]}
      />,
    )
    expect(container.textContent).not.toMatch(/blocked cohort/)
    expect(screen.getByText(/0 of 1 green/)).toBeTruthy()
  })
})
