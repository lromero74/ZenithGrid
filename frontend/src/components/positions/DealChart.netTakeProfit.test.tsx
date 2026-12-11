/**
 * T-fee-mp-consistency regression: the DealChart TP line must mark the
 * backend net trigger (tp_min_profit_price) when the payload carries it,
 * falling back to the gross fee-adjusted target only when null/absent.
 *
 * Non-masking: the real DealChart and real TP-price selection run; only the
 * canvas layer (lightweight-charts, no jsdom canvas) is recorded — same
 * boundary as the sibling DealChart suite — plus the candles API stub.
 */
import { describe, test, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type PlottedPoint = { time: unknown; value: number }
interface RecordedSeries {
  title: unknown
  points: PlottedPoint[]
}
const recordedByContainer = new Map<string, RecordedSeries[]>()

vi.mock('lightweight-charts', () => ({
  createChart: (container: Element) => {
    const id = (container as HTMLElement).id || ''
    const series = (opts: { title?: unknown }) => {
      const rec: RecordedSeries = { title: opts?.title, points: [] }
      recordedByContainer.set(id, [...(recordedByContainer.get(id) ?? []), rec])
      return { setData: (d: PlottedPoint[]) => rec.points.push(...d) }
    }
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

// avg 100, t=2%: converged fallback = 100 * 1.006*1.02/0.994 ~= 103.2309
// (no recorded entry fee on the fixture, so the flat taker rate applies).
// Backend net trigger fixture: 103.2244.
const position = (overrides = {}) =>
  ({
    product_id: 'BTC-USDC',
    direction: 'long',
    average_buy_price: 100,
    total_base_acquired: 1,
    total_quote_spent: 100,
    strategy_config_snapshot: { take_profit_percentage: 2 },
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

function tpSeriesValues(): number[] {
  const all = [...recordedByContainer.values()].flat()
  const tp = all.filter((s) => s.title === 'TP')
  expect(tp.length).toBeGreaterThan(0)
  const values = tp.flatMap((s) => s.points.map((p) => p.value))
  expect(values.length).toBeGreaterThan(0)
  return values
}

describe('DealChart net take-profit line', () => {
  beforeEach(() => {
    localStorage.clear()
    recordedByContainer.clear()
  })

  test('TP line marks the backend net trigger when present', async () => {
    await mount(position({ tp_min_profit_price: 103.2244 }))
    for (const v of tpSeriesValues()) {
      expect(v).toBeCloseTo(103.2244, 2)
    }
  })

  test('TP line falls back to the converged target when the net price is absent', async () => {
    await mount(position({ tp_min_profit_price: null }))
    for (const v of tpSeriesValues()) {
      expect(v).toBeCloseTo(103.2309, 2)
    }
  })
})
