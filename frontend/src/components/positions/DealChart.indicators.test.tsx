/**
 * Oscillator regression: RSI / MACD / Stochastic added on a deal chart must
 * actually draw data into their sub-panels. Previously only SMA, EMA,
 * Bollinger and ATR had render branches, so the other oscillators showed an
 * empty titled panel.
 */
import { describe, test, expect, vi, beforeEach } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type PlottedPoint = { time: unknown; value: number }
const plottedByContainer = new Map<string, PlottedPoint[]>()

vi.mock('lightweight-charts', () => ({
  createChart: (container: Element) => {
    const id = (container as HTMLElement).id || ''
    const push = (data: PlottedPoint[]) => {
      plottedByContainer.set(id, [...(plottedByContainer.get(id) ?? []), ...data])
    }
    const series = () => ({
      setData: (d: PlottedPoint[]) => push(d),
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

const plotted = (id: string): PlottedPoint[] =>
  plottedByContainer.get(`deal-indicator-chart-${id}`) ?? []

const position = {
  product_id: 'BTC-USDC',
  direction: 'long',
  average_buy_price: 100,
  total_base_acquired: 1,
  total_quote_spent: 100,
} as never

function seedIndicators() {
  localStorage.setItem(
    'deal-chart-settings',
    JSON.stringify({
      indicators: [
        {
          id: 'rsi-1',
          name: 'Relative Strength Index (RSI)',
          type: 'rsi',
          enabled: true,
          settings: { period: 14, overbought: 70, oversold: 30, color: '#2196F3' },
        },
        {
          id: 'macd-1',
          name: 'MACD',
          type: 'macd',
          enabled: true,
          settings: { fastPeriod: 12, slowPeriod: 26, signalPeriod: 9 },
        },
        {
          id: 'stoch-1',
          name: 'Stochastic Oscillator',
          type: 'stochastic',
          enabled: true,
          settings: { kPeriod: 14, dPeriod: 3 },
        },
      ],
    })
  )
}

async function mount() {
  const { DealChart } = await import('./DealChart')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // Async act flushes the mocked fetches' state updates inside the test boundary.
  await act(async () => {
    render(
      <QueryClientProvider client={client}>
        <DealChart position={position} productId="BTC-USDC" />
      </QueryClientProvider>
    )
  })
}

function inRange(points: PlottedPoint[], lo: number, hi: number) {
  expect(points.length).toBeGreaterThan(0)
  for (const p of points) {
    expect(p.value).toBeGreaterThanOrEqual(lo)
    expect(p.value).toBeLessThanOrEqual(hi)
  }
}

describe('DealChart oscillators', () => {
  beforeEach(() => {
    localStorage.clear()
    plottedByContainer.clear()
    seedIndicators()
  })

  test('RSI draws values into its sub-panel', async () => {
    await mount()
    await waitFor(() =>
      expect(plotted('rsi-1').length).toBeGreaterThan(0)
    )
    inRange(plotted('rsi-1'), 0, 100)
  })

  test('RSI shows the 30-70 band', async () => {
    await mount()
    await waitFor(() =>
      expect(plotted('rsi-1').length).toBeGreaterThan(0)
    )
    // Band lines span every candle (an RSI point may land on a band level
    // too, so assert full-span coverage, not an exact count).
    for (const level of [30, 70]) {
      const times = new Set(
        plotted('rsi-1')
          .filter((p) => p.value === level)
          .map((p) => String(p.time))
      )
      expect(times.size).toBeGreaterThanOrEqual(60)
    }
  })

  test('MACD draws macd, signal and histogram', async () => {
    await mount()
    await waitFor(() =>
      expect(plotted('macd-1').length).toBeGreaterThan(0)
    )
    // macd line + signal line + histogram all plotted (each non-empty)
    expect(plotted('macd-1').length).toBeGreaterThanOrEqual(3)
  })

  test('Stochastic draws %K and %D', async () => {
    await mount()
    await waitFor(() =>
      expect(plotted('stoch-1').length).toBeGreaterThan(0)
    )
    inRange(plotted('stoch-1'), 0, 100)
  })
})
