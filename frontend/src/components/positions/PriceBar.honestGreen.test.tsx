/**
 * T-honest-green regression (RED-first): green must be earned.
 * Longs with a measurable fee-adjusted breakeven:
 * - Buy -> breakeven renders NEUTRAL (track slate, no color claim),
 *   carrying the fee-zone tooltip (amount in quote currency + %);
 * - green starts only at breakeven; red below Buy unchanged;
 * - current-price label/tick follow the same net zones.
 * Shorts and unmeasurable-breakeven longs keep today's gross behavior.
 *
 * Non-masking: the real PriceBar and real fee math run; pnl is a data stub
 * (same as sibling suites), network untouched.
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'

// avg 100, base 10, spent 1000, entry fees 6 (0.6% calibrated leg).
// breakeven = 1006 / (10 * 0.994) ~= 101.20724, fee zone ~= 1.2072 USDC ~= 1.21%.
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

// Fill segments share `absolute h-full rounded-full`; SO ticks do not.
const fills = (container: HTMLElement, color: string) =>
  [...container.querySelectorAll(`.absolute.h-full.rounded-full.${color}`)] as HTMLElement[]

describe('PriceBar honest green (longs)', () => {
  test('inside the fee zone: neutral, not green, not amber; tooltip explains the zone', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={100.5}
        pnl={pnl(100.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-slate-700').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(0)
    expect(fills(container, 'bg-amber-500').length).toBe(0)
    const title = fills(container, 'bg-slate-700')[0].getAttribute('title') ?? ''
    expect(title).toContain('Fee coverage zone')
    expect(title).toContain('trading fees')
    expect(title).toContain('1.2072 USDC')
    expect(title).toContain('1.21%')
  })

  test('above breakeven: neutral fee leg plus green profit leg; label green', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={102}
        pnl={pnl(102, 0.8)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-slate-700').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(1)
    expect(screen.getByText('+0.80% 102.00 USDC').className).toContain('text-green-400')
  })

  test('below Buy: red only, label red, unchanged', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={99}
        pnl={pnl(99, -1.6)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-red-500').length).toBe(1)
    expect(fills(container, 'bg-slate-700').length).toBe(0)
    expect(fills(container, 'bg-green-500').length).toBe(0)
    expect(screen.getByText('-1.60% 99.00 USDC').className).toContain('text-red-400')
  })

  test('in-zone label claims no color (neutral slate)', () => {
    render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={100.5}
        pnl={pnl(100.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('-0.10% 100.50 USDC').className).toContain('text-slate-400')
  })

  test('unmeasurable breakeven keeps gross single-fill behavior', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: null, total_base_acquired: 0 })}
        currentPrice={100.5}
        pnl={pnl(100.5, 0.4)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-green-500').length).toBe(1)
    expect(fills(container, 'bg-slate-700').length).toBe(0)
  })
})

describe('PriceBar honest green: shorts unchanged', () => {
  test('gross single fill, no neutral band', () => {
    const { container } = render(
      <PriceBar
        position={position({ direction: 'short', tp_min_profit_price: null })}
        currentPrice={101}
        pnl={pnl(101, 1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-slate-700').length).toBe(0)
    expect(fills(container, 'bg-amber-500').length).toBe(0)
  })
})

describe('PriceBar honest green: shorts mirror on the cover breakeven', () => {
  // Short entry anchor is the populated short aggregate (prod shape:
  // average_buy_price stays 0 for shorts). Cover breakeven mirrors the
  // backend short branch of calculate_profit:
  // (1000-6)/(10*1.006) ~= 98.8072, fee zone ~= 1.1928 USDC ~= 1.19%.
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

  test('inside the fee zone: neutral, not green; tooltip explains the zone', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={99.5}
        pnl={pnl(99.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-slate-700').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(0)
    const title = fills(container, 'bg-slate-700')[0].getAttribute('title') ?? ''
    expect(title).toContain('Fee coverage zone')
    expect(title).toContain('1.1928 USDC')
    expect(title).toContain('1.19%')
  })

  test('below cover breakeven: neutral fee leg plus green profit leg; label green', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={98}
        pnl={pnl(98, 0.8)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-slate-700').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(1)
    expect(screen.getByText('+0.80% 98.00 USDC').className).toContain('text-green-400')
  })

  test('above entry: red only, label red; gross MP pip unchanged', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={101}
        pnl={pnl(101, -1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-red-500').length).toBe(1)
    expect(fills(container, 'bg-slate-700').length).toBe(0)
    expect(screen.getByText('-1.00% 101.00 USDC').className).toContain('text-red-400')
    expect(screen.getByText('MP 102.00 USDC')).toBeTruthy()
  })
})
