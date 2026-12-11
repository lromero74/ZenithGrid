/**
 * DealChart with a locked ATR plan that ends before the effective ladder:
 * grace levels added after the lock must still draw (amber, G-labeled),
 * derived from the plan's frozen ATR params — never recomputed.
 *
 * Same boundary as the sibling DealChart suites: the real DealChart runs and
 * only the canvas layer (lightweight-charts, no jsdom canvas) is recorded,
 * plus the candles API stub. Price lines are recorded alongside series.
 */
import { describe, test, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

interface RecordedPriceLine {
  price: number
  color: string
  title: unknown
}
const recordedPriceLines: RecordedPriceLine[] = []

vi.mock('lightweight-charts', () => ({
  createChart: () => {
    const series = () => ({
      setData: () => {},
      createPriceLine: (opts: RecordedPriceLine) => {
        recordedPriceLines.push({ ...opts })
        return {}
      },
    })
    return {
      addLineSeries: series,
      addHistogramSeries: series,
      addCandlestickSeries: series,
      addBarSeries: series,
      removeSeries: () => {},
      remove: () => {},
      timeScale: () => ({
        fitContent: () => {},
        setVisibleRange: () => {},
        scrollToRealTime: () => {},
        getVisibleLogicalRange: () => null,
        getVisibleRange: () => null,
        subscribeVisibleTimeRangeChange: () => {},
        unsubscribeVisibleTimeRangeChange: () => {},
      }),
      priceScale: () => ({ applyOptions: () => {} }),
      applyOptions: () => {},
    }
  },
  ColorType: { Solid: 'solid' },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 },
}))

const candles = Array.from({ length: 60 }, (_, i) => {
  const close = 100 + i * 0.5 + (i % 3)
  return {
    time: 1700000000 + i * 300,
    open: close - 0.2,
    high: close + 0.4,
    low: close - 0.4,
    close,
  }
})

vi.mock('../../services/api', () => ({
  api: {
    get: vi.fn(async () => ({ data: { candles } })),
  },
  botsApi: {
    getById: vi.fn(async () => null),
  },
}))

// Locked plan: 5 stored targets (entry 100, base_dev 2.0, scale 1.0, long).
const position = (overrides = {}) =>
  ({
    product_id: 'BTC-USDC',
    status: 'open',
    direction: 'long',
    average_buy_price: 100,
    safety_orders_deployed: 0,
    trade_count: 1,
    strategy_config_snapshot: {
      max_safety_orders: 4,
      grace_safety_orders: 8,
      take_profit_percentage: 2,
    },
    safety_order_plan: {
      locked: true,
      entry_price: 100,
      base_deviation_pct: 2.0,
      step_scale: 1.0,
      direction: 'long',
      max_safety_orders: 5,
      targets: [1, 2, 3, 4, 5].map((n) => ({
        order_number: n,
        deviation_pct: 2 * n,
        price: 100 - 2 * n,
      })),
    },
    ...overrides,
  }) as never

async function mount(pos: never) {
  const { DealChart } = await import('./DealChart')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={client}>
        <DealChart position={pos} productId="BTC-USDC" />
      </QueryClientProvider>
    )
  })
}

function soLines(): RecordedPriceLine[] {
  const lines = recordedPriceLines.filter(
    (l) => typeof l.title === 'string' && /^(SO|G)\d+$/.test(l.title)
  )
  expect(lines.length).toBeGreaterThan(0)
  return lines
}

describe('DealChart locked-plan grace pips', () => {
  beforeEach(() => {
    localStorage.clear()
    recordedPriceLines.length = 0
  })

  test('locked plan with 5 targets + grace 8 on a max-4 config: 12 pips', async () => {
    await mount(position())
    const lines = soLines()
    expect(lines).toHaveLength(12)
    // Stored targets win: frozen prices stay byte-identical.
    for (let n = 1; n <= 5; n++) {
      const line = lines.find((l) => l.title === (n <= 4 ? `SO${n}` : 'G1'))
      expect(line).toBeTruthy()
      expect(line!.price).toBeCloseTo(100 - 2 * n, 10)
    }
    // Derived grace levels: geometric series with scale 1.0.
    for (let n = 6; n <= 12; n++) {
      const line = lines.find((l) => l.title === `G${n - 4}`)
      expect(line).toBeTruthy()
      expect(line!.price).toBeCloseTo(100 - 2 * n, 10)
      expect(line!.color).toBe('#eab308')
    }
  })

  test('locked plan already covering the ladder draws unchanged', async () => {
    await mount(
      position({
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
    )
    expect(soLines()).toHaveLength(12)
  })

  test('no plan keeps the unchanged fallback path', async () => {
    await mount(position({ safety_order_plan: null }))
    // price_deviation is unset in the snapshot, so no SO lines draw.
    expect(recordedPriceLines.length).toBe(0)
  })
})
