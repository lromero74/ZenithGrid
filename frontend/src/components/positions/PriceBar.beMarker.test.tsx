/**
 * T-be-marker-amber regression (RED-first): a break-even tick marks exactly
 * where green starts (feeAdjustedBreakevenPrice longs, coverBreakevenPrice
 * shorts), labeled like the other markers with a fee-adjusted tooltip; the
 * Buy->BE segment is amber again with the fee-coverage hover.
 *
 * Non-masking: the real PriceBar and real fee math run; pnl is a data stub
 * (same as sibling suites), network untouched.
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'

// avg 100, base 10, spent 1000, entry fees 6 (0.6% calibrated leg).
// breakeven = 1006 / (10 * 0.994) ~= 101.20724 -> 'BE 101.21 USDC'.
const position = (overrides = {}) =>
  ({
    average_buy_price: 100,
    total_base_acquired: 10,
    total_quote_spent: 1000,
    entry_fees_quote: 6,
    safety_orders_deployed: 0,
    direction: 'long',
    product_id: 'ADA-USDC',
    strategy_config_snapshot: {},
    ...overrides,
  }) as never

const strategyConfig = {
  max_safety_orders: 0,
  price_deviation: 2.0,
  safety_order_step_scale: 1.0,
  take_profit_percentage: 2,
}

const pnl = (currentPrice: number, percent: number) =>
  ({ currentPrice, percent }) as never

// BE tick shares the SO tick pattern (w-px); the amber fee fill does not.
const beTicks = (container: HTMLElement) =>
  [...container.querySelectorAll('.w-px.bg-amber-500')] as HTMLElement[]

describe('PriceBar BE marker (longs)', () => {
  test('tick at breakeven with BE label and fee-adjusted tooltip', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2309 })}
        currentPrice={102}
        pnl={pnl(102, 0.8)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('BE 101.21 USDC')).toBeTruthy()
    const ticks = beTicks(container)
    expect(ticks.length).toBe(1)
    expect(ticks[0].parentElement!.getAttribute('title')).toBe(
      'Break-even after fees: 101.21 USDC',
    )
  })

  test('BE label hides when crowded by the bottom current label, tick + tooltip stay', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2309 })}
        currentPrice={100.5}
        pnl={pnl(100.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.queryByText('BE 101.21 USDC')).toBeNull()
    const ticks = beTicks(container)
    expect(ticks.length).toBe(1)
    expect(ticks[0].parentElement!.getAttribute('title')).toBe(
      'Break-even after fees: 101.21 USDC',
    )
  })

  test('no BE tick when breakeven is unmeasurable', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: null, total_base_acquired: 0 })}
        currentPrice={100.5}
        pnl={pnl(100.5, 0.4)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(beTicks(container).length).toBe(0)
    expect(screen.queryByText(/BE 100/)).toBeNull()
  })
})

describe('PriceBar BE marker (shorts)', () => {
  // Short prod shape: sell aggregates populated, average_buy_price 0.
  // Cover breakeven = (1000-6)/(10*1.006) ~= 98.8072 -> 'BE 98.81 USDC'.
  const shortPosition = (overrides = {}) =>
    ({
      average_buy_price: 0,
      short_average_sell_price: 100,
      short_total_sold_base: 10,
      short_total_sold_quote: 1000,
      entry_fees_quote: 6,
      safety_orders_deployed: 0,
      direction: 'short',
      product_id: 'ADA-USDC',
      strategy_config_snapshot: {},
      ...overrides,
    }) as never

  test('tick at the cover breakeven with label and tooltip', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={95}
        pnl={pnl(95, -2)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('BE 98.81 USDC')).toBeTruthy()
    const ticks = beTicks(container)
    expect(ticks.length).toBe(1)
    expect(ticks[0].parentElement!.getAttribute('title')).toBe(
      'Break-even after fees: 98.81 USDC',
    )
  })

  test('crowded short BE: label hides, tick + tooltip stay', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={99}
        pnl={pnl(99, -0.4)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.queryByText('BE 98.81 USDC')).toBeNull()
    const ticks = beTicks(container)
    expect(ticks.length).toBe(1)
    expect(ticks[0].parentElement!.getAttribute('title')).toBe(
      'Break-even after fees: 98.81 USDC',
    )
  })
})

describe('PriceBar amber fee band restored', () => {
  test('Buy->BE segment is amber again with the fee-coverage hover', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2309 })}
        currentPrice={100.5}
        pnl={pnl(100.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    const amber = [
      ...container.querySelectorAll('.absolute.h-full.rounded-full.bg-amber-500'),
    ] as HTMLElement[]
    expect(amber.length).toBe(1)
    const title = amber[0].getAttribute('title') ?? ''
    expect(title).toContain('Fee coverage zone')
    expect(title).toContain('1.2072 USDC')
  })
})
