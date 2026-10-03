/**
 * Tests for PriceBar — specifically the safety-order label regression where deals
 * with 4+ SOs hid every middle SO label (only first + last rendered).
 */
import { describe, test, expect, vi, afterEach } from 'vitest'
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
        soDisplayLimit={2}
      />
    )
    expect(screen.getByText('SO1')).toBeTruthy()
    expect(screen.getByText('SO2')).toBeTruthy()
    for (const n of [3, 4, 5]) expect(screen.queryByText(`SO${n}`)).toBeNull()
    expect(screen.getByText('+3 more SOs')).toBeTruthy()
  })

  describe('label overlap detection', () => {
    // jsdom never lays anything out, so getBoundingClientRect defaults to an
    // all-zero rect — the component's own overlap-detection logic must be
    // exercised by mocking real rects for each label, keyed by its text so
    // Buy/Current/Target can each get a distinct one.
    function mockLabelRects(rectsByTextMatch: Record<string, { left: number; right: number }>) {
      return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
        this: HTMLElement
      ) {
        const text = this.textContent || ''
        const match = Object.keys(rectsByTextMatch).find((key) => text.includes(key))
        const rect = match ? rectsByTextMatch[match] : { left: 0, right: 0 }
        return {
          left: rect.left, right: rect.right, top: 0, bottom: 0,
          width: rect.right - rect.left, height: 0, x: rect.left, y: 0,
          toJSON() { return this },
        } as DOMRect
      })
    }

    afterEach(() => {
      vi.restoreAllMocks()
    })

    // entry 100 -> +50% current (150) keeps Buy/Current far apart as a % of
    // the bar (so the existing %-gap heuristic leaves both at 'top'), while
    // target (102) lands close enough to Buy that the heuristic already
    // pushes it to 'bottom' — isolating Buy vs. Current as the only pair
    // that can still be 'top'/'top' for this test to exercise.
    const wideMoveConfig = {
      max_safety_orders: 3,
      price_deviation: 2.5,
      safety_order_step_scale: 1.0,
      take_profit_percentage: 2,
    }
    const wideMovePosition = makePosition(0)
    const wideMovePnl = { currentPrice: 150, percent: 50 } as never

    test('pulls Current to the near tier (shorter tick, no margin) when its real label width overlaps Buy', () => {
      // Overlapping rects: Buy spans [100,220], Current spans [180,320].
      mockLabelRects({ Buy: { left: 100, right: 220 }, '%': { left: 180, right: 320 } })

      const { container } = render(
        <PriceBar
          position={wideMovePosition}
          currentPrice={150}
          pnl={wideMovePnl}
          strategyConfig={wideMoveConfig}
        />
      )

      // The Current label is the only one styled font-semibold.
      const currentLabel = container.querySelector('.font-semibold') as HTMLElement | null
      expect(currentLabel?.className).toContain('mb-0')
      expect(currentLabel?.className).not.toContain('mb-0.5')
    })

    test('leaves Current at the far tier when the real label widths do not overlap', () => {
      // Same gap-based heuristic as above, but non-overlapping rects this time.
      mockLabelRects({ Buy: { left: 0, right: 50 }, '%': { left: 400, right: 500 } })

      const { container } = render(
        <PriceBar
          position={wideMovePosition}
          currentPrice={150}
          pnl={wideMovePnl}
          strategyConfig={wideMoveConfig}
        />
      )

      const currentLabel = container.querySelector('.font-semibold') as HTMLElement | null
      expect(currentLabel?.className).toContain('mb-0.5')
    })

    test('pulls Target to the near tier when it overlaps Buy, even with Current already below the bar (reported regression)', () => {
      // entry 100, current 101, target 102: Buy/Current and Current/Target
      // are both close enough (%-gap heuristic) to push Current below the
      // bar and, because of that, Target back to the top alongside Buy —
      // matching the exact case reported: Buy and MP (target) collide while
      // Current sits fine on its own below the bar.
      mockLabelRects({
        Buy: { left: 100, right: 220 },
        MP: { left: 180, right: 300 }, // overlaps Buy
        '%': { left: 500, right: 600 }, // Current — nowhere near either
      })

      const { container } = render(
        <PriceBar
          position={makePosition(0)}
          currentPrice={101}
          pnl={{ currentPrice: 101, percent: 1 } as never}
          strategyConfig={{
            max_safety_orders: 3,
            price_deviation: 2.5,
            safety_order_step_scale: 1.0,
            take_profit_percentage: 2,
          }}
        />
      )

      const targetLabel = Array.from(container.querySelectorAll('.text-emerald-400')).find((el) =>
        el.textContent?.startsWith('MP')
      ) as HTMLElement | undefined
      // Must have actually moved to the near tier (shorter tick, no margin)
      // — the earlier side-flip approach left it stuck overlapping Buy
      // because a same-pass check compared Target's stale pre-flip rect to
      // Current's.
      expect(targetLabel?.className).toContain('mb-0')
      expect(targetLabel?.className).not.toContain('mb-0.5')
    })

    test('Buy always stays at the far tier (fixed anchor)', () => {
      mockLabelRects({
        Buy: { left: 100, right: 220 },
        MP: { left: 180, right: 300 },
        '%': { left: 500, right: 600 },
      })

      const { container } = render(
        <PriceBar
          position={makePosition(0)}
          currentPrice={101}
          pnl={{ currentPrice: 101, percent: 1 } as never}
          strategyConfig={{
            max_safety_orders: 3,
            price_deviation: 2.5,
            safety_order_step_scale: 1.0,
            take_profit_percentage: 2,
          }}
        />
      )

      const buyLabel = Array.from(container.querySelectorAll('.text-slate-400')).find((el) =>
        el.textContent?.startsWith('Buy')
      ) as HTMLElement | undefined
      expect(buyLabel?.className).toContain('mb-0.5')
    })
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
        soDisplayLimit={4}
      />
    )
    for (const n of [1, 2, 3]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.getByText('G1')).toBeTruthy()
    expect(screen.queryByText('G2')).toBeNull()
    expect(screen.getByText('+1 more SO')).toBeTruthy()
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
        soDisplayLimit={1}
      />
    )
    for (const n of [1, 2, 3, 4]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.queryByText('SO5')).toBeNull()
    expect(screen.getByText('+1 more SO')).toBeTruthy()
  })

  test("'all' renders every level with no overflow hint", () => {
    render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={wideConfig}
        soDisplayLimit="all"
      />
    )
    for (const n of [1, 2, 3, 4, 5]) expect(screen.getByText(`SO${n}`)).toBeTruthy()
    expect(screen.queryByText(/more/)).toBeNull()
  })
})

describe('PriceBar primed TP glow', () => {
  const primedProps = (currentPrice: number) => ({
    // tp_min_profit_price is the backend's net-of-fees gate price for a 2% target.
    position: { ...makePosition(), tp_min_profit_price: 102.6 } as never,
    currentPrice,
    pnl: { currentPrice, percent: 2 } as never,
    strategyConfig,
    fundsUsedPercent: 31,
  })

  test('glows within a modest move of the fee-adjusted execution price', () => {
    localStorage.setItem('pricebar-primed-glow', 'on')
    const { container } = render(<PriceBar {...primedProps(102.4)} />)
    expect(container.querySelector('.primed-glow')).toBeTruthy()
  })

  test('stays dark when the backend gate price is unknown (null)', () => {
    localStorage.setItem('pricebar-primed-glow', 'on')
    const { container } = render(
      <PriceBar {...primedProps(102.4)} position={{ ...makePosition(), tp_min_profit_price: null } as never} />
    )
    expect(container.querySelector('.primed-glow')).toBeNull()
  })

  test('stays dark farther away', () => {
    localStorage.setItem('pricebar-primed-glow', 'on')
    const { container } = render(<PriceBar {...primedProps(101)} />)
    expect(container.querySelector('.primed-glow')).toBeNull()
  })

  describe('minimum mode needs the exit criteria met', () => {
    const minimumProps = (armed: boolean | null | undefined) => ({
      ...primedProps(102.4),
      position: { ...makePosition(), tp_min_profit_price: 102.6, tp_condition_armed: armed } as never,
      strategyConfig: { ...strategyConfig, take_profit_mode: 'minimum' },
    })

    test('dark when the conditions have not fired, even right at the target', () => {
      localStorage.setItem('pricebar-primed-glow', 'on')
      for (const armed of [false, null, undefined]) {
        const { container, unmount } = render(<PriceBar {...minimumProps(armed)} />)
        expect(container.querySelector('.primed-glow')).toBeNull()
        unmount()
      }
    })

    test('glows once the conditions are met and price is close to the net target', () => {
      localStorage.setItem('pricebar-primed-glow', 'on')
      const { container } = render(<PriceBar {...minimumProps(true)} />)
      expect(container.querySelector('.primed-glow')).toBeTruthy()
    })

    test('met criteria alone do not glow when price is still far from the target', () => {
      localStorage.setItem('pricebar-primed-glow', 'on')
      const props = { ...minimumProps(true), ...primedProps(101), position: minimumProps(true).position }
      const { container } = render(<PriceBar {...props} strategyConfig={minimumProps(true).strategyConfig} />)
      expect(container.querySelector('.primed-glow')).toBeNull()
    })
  })

  test('fixed mode ignores the flag (price is the only criterion)', () => {
    localStorage.setItem('pricebar-primed-glow', 'on')
    const { container } = render(
      <PriceBar
        {...primedProps(102.4)}
        position={{ ...makePosition(), tp_min_profit_price: 102.6, tp_condition_armed: false } as never}
        strategyConfig={{ ...strategyConfig, take_profit_mode: 'fixed' }}
      />
    )
    expect(container.querySelector('.primed-glow')).toBeTruthy()
  })

  test('toggle off kills the glow even when primed', () => {
    localStorage.setItem('pricebar-primed-glow', 'off')
    const { container } = render(<PriceBar {...primedProps(102.4)} />)
    expect(container.querySelector('.primed-glow')).toBeNull()
  })

  test('settings toggle updates a mounted card without reload', async () => {
    const { setPrimedGlowEnabled } = await import('./primedGlow')
    localStorage.setItem('pricebar-primed-glow', 'on')
    const { container } = render(<PriceBar {...primedProps(102.4)} />)
    expect(container.querySelector('.primed-glow')).toBeTruthy()
    const { act } = await import('@testing-library/react')
    act(() => {
      setPrimedGlowEnabled(false)
    })
    expect(container.querySelector('.primed-glow')).toBeNull()
    act(() => {
      setPrimedGlowEnabled(true)
    })
    expect(container.querySelector('.primed-glow')).toBeTruthy()
  })
})

describe('PriceBar closing strip', () => {
  const closingViaLimit = {
    ...makePosition(),
    closing_via_limit: true,
  } as never
  const liveExit = {
    ...makePosition(),
    live_orders: [
      {
        order_kind: 'Exit',
        side: 'SELL',
        resting_side: 'ask',
        status: 'pending',
        is_post_only: false,
        limit_price: 102,
        filled_base: 0,
        remaining_base: 1,
        fill_pct: 0,
      },
    ],
  } as never

  const barProps = {
    currentPrice: 99,
    pnl: { currentPrice: 99, percent: -1 } as never,
    strategyConfig,
    fundsUsedPercent: 0,
  }

  test('replaces the bar with a pulsing Closing strip when closing via limit', () => {
    const { container } = render(<PriceBar position={closingViaLimit} {...barProps} />)
    expect(screen.getByText(/Closing/)).toBeTruthy()
    expect(container.querySelector('.animate-pulse')).toBeTruthy()
    expect(screen.queryByText('SO1')).toBeNull()
  })

  test('replaces the bar when a live exit order is resting', () => {
    render(<PriceBar position={liveExit} {...barProps} />)
    expect(screen.getByText(/Closing/)).toBeTruthy()
    expect(screen.queryByText('SO1')).toBeNull()
  })

  test('open position without an exit keeps the full bar', () => {
    render(<PriceBar position={makePosition()} {...barProps} />)
    expect(screen.queryByText(/Closing/)).toBeNull()
    expect(screen.getByText('SO1')).toBeTruthy()
  })
})

describe('PriceBar header copy (v3.57.27)', () => {
  test('no Filled label anywhere near the bar', () => {
    const { container } = render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={strategyConfig}
        soDisplayLimit={1}
      />
    )
    expect(screen.queryByText(/Filled/)).toBeNull()
    expect(container.textContent).not.toMatch(/Filled/)
  })

  test('no header row when nothing is hidden', () => {
    const { container } = render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={strategyConfig}
        soDisplayLimit="all"
      />
    )
    expect(container.querySelector('.mb-1.flex')).toBeNull()
  })

  test('header row present when levels are hidden', () => {
    const { container } = render(
      <PriceBar
        position={makePosition()}
        currentPrice={99}
        pnl={{ currentPrice: 99, percent: -1 } as never}
        strategyConfig={strategyConfig}
        soDisplayLimit={1}
      />
    )
    expect(container.querySelector('.mb-1.flex')).toBeTruthy()
  })
})
