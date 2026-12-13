/**
 * Fee zone under fire: when the price line is "on fire" (fx active, profit),
 * the amber fee-coverage segment (entry -> breakeven) must stay visible as a
 * DOM element while the fx canvas paints only the earned part (its span
 * starts at breakeven, so the amber underneath shows through). Loss-side
 * rendering under fx is unchanged; fx-inactive rendering is byte-identical.
 */
import { describe, test, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { PriceBar } from './PriceBar'

// avg 100, base 10, spent 1000, entry fees 6 (0.6% calibrated leg).
// breakeven = 1006 / (10 * 0.994) ~= 101.207; gate 103.2244.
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
    tp_min_profit_price: 103.2244,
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

// Fill segments share `absolute h-full rounded-full`; the track shares plain
// `rounded-full` only, so this scopes to the fill segments.
const fills = (container: HTMLElement, color: string) =>
  [...container.querySelectorAll(`.absolute.h-full.rounded-full.${color}`)] as HTMLElement[]

const enable = () =>
  localStorage.setItem('pricebar-effects', JSON.stringify({ enabled: true }))

// Cover the no-context fallback while checking the fee overlay DOM in jsdom.
beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})

afterEach(() => {
  vi.restoreAllMocks()
  cleanup()
  localStorage.clear()
})

describe('PriceBar fee zone under fire', () => {
  test('fx-active profit: amber fee segment stays with the entry->BE span', () => {
    enable()
    const { container } = render(
      <PriceBar
        position={position()}
        currentPrice={104}
        pnl={pnl(104, 2.1)}
        strategyConfig={strategyConfig}
      />,
    )
    // The fire canvas paints the earned part only.
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
    // Amber fee leg still rendered as a DOM element; no green DOM leg.
    const amber = fills(container, 'bg-amber-500')
    expect(amber.length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(0)
    // Same span as the fx-inactive amber leg: entry -> breakeven.
    cleanup()
    const rested = render(
      <PriceBar
        position={position()}
        currentPrice={104}
        pnl={pnl(104, 2.1)}
        strategyConfig={strategyConfig}
      />,
    )
    const restedAmber = fills(rested.container, 'bg-amber-500')
    expect(restedAmber.length).toBe(1)
    expect(amber[0].style.left).toBe(restedAmber[0].style.left)
    expect(amber[0].style.width).toBe(restedAmber[0].style.width)
  })

  test('fx-active loss side unchanged: single fill, no amber', () => {
    enable()
    const { container } = render(
      <PriceBar
        position={position()}
        currentPrice={96}
        pnl={pnl(96, -2.4)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.getByTestId('price-bar-fx')).toBeTruthy()
    expect(fills(container, 'bg-amber-500').length).toBe(0)
    expect(fills(container, 'bg-green-500').length).toBe(0)
    expect(fills(container, 'bg-red-500').length).toBe(0)
    expect(fills(container, 'bg-transparent').length).toBe(1)
  })

  test('fx-inactive rendering unchanged: amber fee leg plus green profit leg', () => {
    const { container } = render(
      <PriceBar
        position={position()}
        currentPrice={104}
        pnl={pnl(104, 2.1)}
        strategyConfig={strategyConfig}
      />,
    )
    expect(screen.queryByTestId('price-bar-fx')).toBeNull()
    expect(fills(container, 'bg-amber-500').length).toBe(1)
    expect(fills(container, 'bg-green-500').length).toBe(1)
  })
})
