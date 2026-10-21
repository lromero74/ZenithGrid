/**
 * T-fee-mp-consistency regression: the drawn MP pip and the bar fill must
 * tell the same fee-NET story as the $/% figures and the engine gate.
 *
 * - MP pip sits at the backend net trigger (tp_min_profit_price) when the
 *   payload carries it, gross target only as fallback when null/absent.
 * - Fee band (longs, T-be-marker-amber restores amber): entry -> breakeven
 *   renders AMBER (fee coverage), green only above breakeven; below entry
 *   stays red as today. A BE tick marks where green starts (see beMarker).
 *   (T-honest-green briefly rendered this stretch neutral track-slate.)
 * - $/% display basis unchanged; shorts keep today's behavior.
 *
 * Non-masking: the real PriceBar and real fee math run; pnl is a data stub
 * (same as sibling suites), network is untouched (no queries here).
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'
import { feeAdjustedBreakevenPrice } from './positionUtils'

// avg 100, base 10, spent 1000, entry fees 6 (0.6% calibrated leg).
// breakeven = 1006 / (10 * 0.994) ~= 101.207.
// net trigger (t=2%): floor ~= 3.2244% -> 103.224.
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

// Fill segments share `absolute h-full rounded-full`; SO ticks do not, so
// the selector scopes to the absolute fill segments (the bar track shares
// plain `rounded-full`, and grace ticks share neither prefix).
const fills = (container: HTMLElement, color: string) =>
  [...container.querySelectorAll(`.absolute.h-full.rounded-full.${color}`)] as HTMLElement[]

describe('feeAdjustedBreakevenPrice', () => {
  test('net-zero price covers spent + entry fees + calibrated exit fee', () => {
    expect(
      feeAdjustedBreakevenPrice({ baseAmount: 10, quoteSpent: 1000, entryFeesQuote: 6 }),
    ).toBeCloseTo(101.207, 2)
  })

  test('null when uncomputable (no base, degenerate fee rate)', () => {
    expect(
      feeAdjustedBreakevenPrice({ baseAmount: 0, quoteSpent: 1000, entryFeesQuote: 6 }),
    ).toBeNull()
  })
})

describe('PriceBar net MP pip', () => {
  test('pip sits at the backend net trigger when present', () => {
    render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={101}
        pnl={pnl(101, 0.5)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('MP 103.22 USDC')).toBeTruthy()
    expect(screen.queryByText('MP 102.00 USDC')).toBeNull()
  })

  test('pip falls back to the converged target (tp semantics) when the net price is absent', () => {
    render(
      <PriceBar
        position={position({ tp_min_profit_price: null })}
        currentPrice={101}
        pnl={pnl(101, 0.5)}
        strategyConfig={strategyConfig}
      />,
    )
    // 100 * 1.006*1.02/0.994 ~= 103.2309: the shared fallback, not gross 102.
    expect(screen.getByText('MP 103.23 USDC')).toBeTruthy()
    expect(screen.queryByText('MP 102.00 USDC')).toBeNull()
  })
})

describe('PriceBar fee band (longs)', () => {
  test('between entry and breakeven: amber, not green', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={100.5}
        pnl={pnl(100.5, -0.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-amber-500').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(0)
  })

  test('above breakeven: amber fee leg plus green profit leg', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={102}
        pnl={pnl(102, 0.8)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-amber-500').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(1)
  })

  test('below entry: red only, unchanged', () => {
    const { container } = render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={99}
        pnl={pnl(99, -1.6)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(fills(container, 'bg-red-500').length).toBe(1)
    expect(fills(container, 'bg-amber-500').length).toBe(0)
    expect(fills(container, 'bg-green-500').length).toBe(0)
  })

  test('display basis unchanged: current label still shows the net % as passed in', () => {
    render(
      <PriceBar
        position={position({ tp_min_profit_price: 103.2244 })}
        currentPrice={102}
        pnl={pnl(102, 0.8)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('+0.80% 102.00 USDC')).toBeTruthy()
  })
})

describe('PriceBar shorts preserve current behavior', () => {
  const shortPosition = () =>
    position({ direction: 'short', tp_min_profit_price: null })

  test('gross pip and single fill, no fee band', () => {
    const { container } = render(
      <PriceBar
        position={shortPosition()}
        currentPrice={101}
        pnl={pnl(101, 1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByText('MP 102.00 USDC')).toBeTruthy()
    expect(fills(container, 'bg-amber-500').length).toBe(0)
  })
})
