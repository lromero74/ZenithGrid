/**
 * Tests for PriceBar label edge-clamping — labels centered on a marker near
 * the bar's edge used to bleed outside the deal card (Louis, Dec 18, 2026:
 * the MP label ran past the card's right edge on phone width). The tick
 * stays at the true price position; only the label text shifts inward.
 */
import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PriceBar } from './PriceBar'

const makePosition = () =>
  ({
    average_buy_price: 100,
    safety_orders_deployed: 0,
    direction: 'long',
    product_id: 'BASED1-USD',
    strategy_config_snapshot: {},
  }) as never

const noDcaConfig = {
  max_safety_orders: 0,
  price_deviation: 2.5,
  safety_order_step_scale: 1.0,
  take_profit_percentage: 2,
}

const buyLabel = () => screen.getByText(/^Buy /)
const mpLabel = () => screen.getByText(/^MP /)
const currentLabel = () =>
  screen.getByText(
    (_, el) =>
      !!el && el.children.length === 0 && /^[+-]\d+\.\d+% /.test(el.textContent ?? '')
  )

describe('PriceBar label edge clamping', () => {
  test('a runaway current price pushes buy and MP to the left edge and its own label to the right edge', () => {
    // Entry 100, current 200, default 3 SOs extend the range down to ~90.7:
    // buy sits at ~8% of the bar, MP at ~11%, current at ~97%.
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={200}
        pnl={{ currentPrice: 200, percent: 100 } as never}
        strategyConfig={noDcaConfig}
      />
    )
    expect(buyLabel().style.transform).toBe('translateX(50%)')
    expect(mpLabel().style.transform).toBe('translateX(50%)')
    expect(currentLabel().style.transform).toBe('translateX(-50%)')
  })

  test('current price near the left edge left-aligns its label; buy and MP near the right edge right-align', () => {
    // Entry 100, current 60: current sits at ~3% of the bar, buy at ~89%,
    // MP at ~96%.
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={60}
        pnl={{ currentPrice: 60, percent: -40 } as never}
        strategyConfig={noDcaConfig}
      />
    )
    expect(currentLabel().style.transform).toBe('translateX(50%)')
    expect(buyLabel().style.transform).toBe('translateX(-50%)')
    expect(mpLabel().style.transform).toBe('translateX(-50%)')
  })

  test('mid-track labels stay centered on their ticks (no shift)', () => {
    // Entry 100, current 130: buy at ~22% and MP at ~30% of the bar.
    const { unmount } = render(
      <PriceBar
        position={makePosition()}
        currentPrice={130}
        pnl={{ currentPrice: 130, percent: 30 } as never}
        strategyConfig={noDcaConfig}
      />
    )
    expect(buyLabel().style.transform).toBe('')
    expect(mpLabel().style.transform).toBe('')
    unmount()
    // Entry 100, current 96: current at ~37% of the bar.
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={96}
        pnl={{ currentPrice: 96, percent: -4 } as never}
        strategyConfig={noDcaConfig}
      />
    )
    expect(currentLabel().style.transform).toBe('')
  })

  test('the deepest SO label near the left edge shifts inward; a mid-track SO label does not', () => {
    const dcaConfig = { ...noDcaConfig, max_safety_orders: 4 }
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={dcaConfig}
      />
    )
    // SO4 (deepest level) sits at ~11% of the bar; SO1 at ~55%.
    expect(screen.getByText('SO4').style.transform).toBe('translateX(50%)')
    expect(screen.getByText('SO1').style.transform).toBe('')
  })
})
