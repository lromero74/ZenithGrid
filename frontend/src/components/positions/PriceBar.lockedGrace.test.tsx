/**
 * PriceBar with a locked ATR plan that ends before the effective ladder:
 * grace levels added after the lock must still render (amber G-labels),
 * derived from the plan's frozen ATR params — never recomputed.
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'

const storedTargets = [1, 2, 3, 4, 5].map((n) => ({
  order_number: n,
  deviation_pct: 2 * n,
  price: 100 - 2 * n,
}))

const lockedPosition = (overrides = {}) =>
  ({
    average_buy_price: 100,
    safety_orders_deployed: 0,
    direction: 'long',
    product_id: 'BASED1-USD',
    safety_order_plan: {
      locked: true,
      entry_price: 100,
      base_deviation_pct: 2.0,
      step_scale: 1.0,
      direction: 'long',
      max_safety_orders: 5,
      targets: storedTargets,
    },
    ...overrides,
  }) as never

// Max-4 config with 8 grace orders: the effective ladder runs to level 12.
const maxGraceConfig = {
  max_safety_orders: 4,
  grace_safety_orders: 8,
  price_deviation: 2.5,
  safety_order_step_scale: 1.0,
  take_profit_percentage: 2,
}

describe('PriceBar locked-plan grace pips', () => {
  test('locked plan with 5 targets + grace 8 on a max-4 config: 12 pips', () => {
    render(
      <PriceBar
        position={lockedPosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={maxGraceConfig}
      />
    )
    for (const n of [1, 2, 3, 4]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    // Level 5 is past the configured max, so it renders as grace G1.
    for (const g of [1, 2, 3, 4, 5, 6, 7, 8]) {
      expect(screen.getByText(`G${g}`)).toBeTruthy()
    }
  })

  test('derived grace ticks use the amber grace color', () => {
    const { container } = render(
      <PriceBar
        position={lockedPosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={maxGraceConfig}
      />
    )
    expect(screen.getByText('G8').className).toContain('amber')
    expect(container.querySelector('.bg-amber-500')).toBeTruthy()
  })

  test('locked plan already covering the ladder renders unchanged', () => {
    const full = lockedPosition({
      safety_order_plan: {
        locked: true,
        entry_price: 100,
        base_deviation_pct: 2.0,
        step_scale: 1.0,
        direction: 'long',
        max_safety_orders: 12,
        targets: Array.from({ length: 12 }, (_, i) => ({
          order_number: i + 1,
          deviation_pct: 2 * (i + 1),
          price: 100 - 2 * (i + 1),
        })),
      },
    })
    render(
      <PriceBar
        position={full}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={maxGraceConfig}
      />
    )
    for (const n of [1, 2, 3, 4]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    for (const g of [1, 2, 3, 4, 5, 6, 7, 8]) {
      expect(screen.getByText(`G${g}`)).toBeTruthy()
    }
  })

  test('short locked plan derives mirrored grace levels without crashing', () => {
    const short = lockedPosition({
      direction: 'short',
      safety_order_plan: {
        locked: true,
        entry_price: 100,
        base_deviation_pct: 2.0,
        step_scale: 1.0,
        direction: 'short',
        max_safety_orders: 5,
        targets: storedTargets.map((t) => ({ ...t, price: 100 + 2 * t.order_number })),
      },
    })
    render(
      <PriceBar
        position={short}
        currentPrice={101}
        pnl={{ currentPrice: 101, percent: -1 } as never}
        strategyConfig={maxGraceConfig}
      />
    )
    for (const g of [1, 2, 3, 4, 5, 6, 7, 8]) {
      expect(screen.getByText(`G${g}`)).toBeTruthy()
    }
  })

  test('garbage plan params fall back to stored-targets-only without crashing', () => {
    const garbage = lockedPosition({
      safety_order_plan: {
        locked: true,
        direction: 'long',
        targets: storedTargets,
      },
    })
    render(
      <PriceBar
        position={garbage}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={maxGraceConfig}
      />
    )
    for (const n of [1, 2, 3, 4]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.getByText('G1')).toBeTruthy()
    expect(screen.queryByText('G2')).toBeNull()
  })
})
