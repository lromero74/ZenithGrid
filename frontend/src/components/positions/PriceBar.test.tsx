/**
 * Tests for PriceBar — specifically the safety-order label regression where deals
 * with 4+ SOs hid every middle SO label (only first + last rendered).
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'

// Loose shapes — PriceBar reads a handful of fields with defaults.
const makePosition = (deployed = 0) =>
  ({
    average_buy_price: 100,
    safety_orders_deployed: deployed,
    direction: 'long',
    product_id: 'BASED1-USD',
    strategy_config_snapshot: {},
  }) as never

const strategyConfig = {
  max_safety_orders: 4,
  price_deviation: 2.5,
  safety_order_step_scale: 1.0,
  take_profit_percentage: 2,
}

describe('PriceBar safety-order labels', () => {
  test('renders every SO label with 4 levels (no middle labels hidden)', () => {
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={strategyConfig}
        fundsUsedPercent={0}
      />
    )
    for (const n of [1, 2, 3, 4]) {
      expect(screen.getByText(`SO${n}`)).toBeTruthy()
    }
  })
})

describe('PriceBar locked ATR plan', () => {
  test('renders locked ATR target prices instead of static deviation', () => {
    const position = {
      ...makePosition(0),
      safety_order_plan: {
        locked: true,
        targets: [
          { order_number: 1, deviation_pct: 5, price: 95 },
          { order_number: 2, deviation_pct: 10, price: 90 },
        ],
      },
    } as never
    render(
      <PriceBar
        position={position}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={strategyConfig}
        fundsUsedPercent={0}
      />
    )
    expect(screen.getByText('SO1')).toBeTruthy()
    expect(screen.getByText('SO2')).toBeTruthy()
    // Static config has 4 SOs; locked plan only has two targets.
    expect(screen.queryByText('SO3')).toBeNull()
    expect(screen.queryByText('SO4')).toBeNull()
  })
})

describe('PriceBar grace safety orders', () => {
  const graceConfig = {
    max_safety_orders: 3,
    grace_safety_orders: 2,
    price_deviation: 2.0,
    safety_order_step_scale: 1.0,
    take_profit_percentage: 2,
  }

  test('renders configured SOs plus grace G-labels when none filled', () => {
    render(
      <PriceBar
        position={makePosition(0)}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={graceConfig}
        fundsUsedPercent={0}
      />
    )
    for (const n of [1, 2, 3]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    for (const g of [1, 2]) expect(screen.getByText(`G${g}`)).toBeTruthy()
  })

  test('shows grace ticks once configured SOs are exhausted (the reported bug)', () => {
    render(
      <PriceBar
        position={makePosition(3)}
        currentPrice={90}
        pnl={{ currentPrice: 90, percent: -10 } as never}
        strategyConfig={graceConfig}
        fundsUsedPercent={100}
      />
    )
    // Configured SOs all filled — none of SO1..SO3 remain on the bar.
    for (const n of [1, 2, 3]) expect(screen.queryByText(`SO${n}`)).toBeNull()
    // The two grace SOs still render.
    for (const g of [1, 2]) expect(screen.getByText(`G${g}`)).toBeTruthy()
  })

  test('grace tick uses the amber grace color', () => {
    const { container } = render(
      <PriceBar
        position={makePosition(3)}
        currentPrice={90}
        pnl={{ currentPrice: 90, percent: -10 } as never}
        strategyConfig={graceConfig}
        fundsUsedPercent={100}
      />
    )
    const graceLabel = screen.getByText('G1')
    expect(graceLabel.className).toContain('amber')
    expect(container.querySelector('.bg-amber-500')).toBeTruthy()
  })

  test('grace=0 renders no G-labels (unchanged from today)', () => {
    render(
      <PriceBar
        position={makePosition(0)}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={{ ...graceConfig, grace_safety_orders: 0 }}
        fundsUsedPercent={0}
      />
    )
    expect(screen.queryByText('G1')).toBeNull()
    for (const n of [1, 2, 3]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
  })
})

describe('PriceBar soDisplayLimit', () => {
  const wideConfig = {
    max_safety_orders: 5,
    price_deviation: 2.5,
    safety_order_step_scale: 1.0,
    take_profit_percentage: 2,
  }

  test('defaults to all levels when the limit is omitted', () => {
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={wideConfig}
        fundsUsedPercent={0}
      />
    )
    for (const n of [1, 2, 3, 4, 5]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
  })

  test('shows only the next N levels and flags the hidden remainder', () => {
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={wideConfig}
        fundsUsedPercent={0}
        soDisplayLimit={2}
      />
    )
    expect(screen.getByText('SO1')).toBeTruthy()
    expect(screen.getByText('SO2')).toBeTruthy()
    for (const n of [3, 4, 5]) expect(screen.queryByText(`SO${n}`)).toBeNull()
    expect(screen.getByText('+3 more')).toBeTruthy()
  })

  test('limit slices across the SO/grace boundary grace-first deals need', () => {
    const config = {
      max_safety_orders: 3,
      grace_safety_orders: 2,
      price_deviation: 2.0,
      safety_order_step_scale: 1.0,
      take_profit_percentage: 2,
    }
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={config}
        fundsUsedPercent={0}
        soDisplayLimit={4}
      />
    )
    for (const n of [1, 2, 3]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.getByText('G1')).toBeTruthy()
    expect(screen.queryByText('G2')).toBeNull()
    expect(screen.getByText('+1 more')).toBeTruthy()
  })

  test('breached levels stay visible plus the next N below them', () => {
    // Price at 91 has fallen past SO1 (97.5), SO2 (95) and SO3 (92.5): those
    // three stay visible even though the cap is 1, and the cap then covers
    // the next level below them (SO4 at 90) — only SO5 is hidden.
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={91}
        pnl={{ currentPrice: 91, percent: -9 } as never}
        strategyConfig={wideConfig}
        fundsUsedPercent={0}
        soDisplayLimit={1}
      />
    )
    for (const n of [1, 2, 3, 4]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.queryByText('SO5')).toBeNull()
    expect(screen.getByText('+1 more')).toBeTruthy()
  })

  test("'all' renders every level with no overflow hint", () => {
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={wideConfig}
        fundsUsedPercent={0}
        soDisplayLimit="all"
      />
    )
    for (const n of [1, 2, 3, 4, 5]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.queryByText(/more/)).toBeNull()
  })
})
