/**
 * Viewport regression for the trading modal chart: a manual pan must
 * survive data refreshes, and the RSI/MACD sub-panels must track the
 * main chart instead of refitting on every update.
 */
import { describe, test, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type TimeRange = { from: number; to: number }
type ChartHarness = {
  userPan: (from: number, to: number) => void
  getRange: () => TimeRange
  id: string
}

const createdCharts: ChartHarness[] = []
const viewportCalls = { fitContent: 0, scrollToRealTime: 0, setData: 0 }

vi.mock('lightweight-charts', () => ({
  createChart: (container: Element) => {
    const seriesStub = () => ({
      setData: () => {
        viewportCalls.setData += 1
      },
      setMarkers: () => {},
      createPriceLine: () => ({}),
      removePriceLine: () => {},
    })
    let range: TimeRange = { from: 0, to: 99 }
    const subs = new Set<(r: TimeRange | null) => void>()
    const fire = (r: TimeRange) => {
      subs.forEach((cb) => cb({ ...r }))
    }
    const api = {
      addCandlestickSeries: seriesStub,
      addBarSeries: seriesStub,
      addLineSeries: seriesStub,
      addAreaSeries: seriesStub,
      addBaselineSeries: seriesStub,
      addHistogramSeries: seriesStub,
      removeSeries: () => {},
      remove: () => {},
      applyOptions: () => {},
      priceScale: () => ({ applyOptions: () => {} }),
      timeScale: () => ts,
    }
    const ts = {
      fitContent: () => {
        viewportCalls.fitContent += 1
        range = { from: 0, to: 99 }
        fire(range)
      },
      scrollToRealTime: () => {
        viewportCalls.scrollToRealTime += 1
        range = { from: 0, to: 99 }
        fire(range)
      },
      getVisibleLogicalRange: () => ({ ...range }),
      getVisibleRange: () => ({ ...range }),
      setVisibleRange: (r: TimeRange) => {
        range = { from: r.from, to: r.to }
        fire(range)
      },
      subscribeVisibleTimeRangeChange: (cb: (r: TimeRange | null) => void) => {
        subs.add(cb)
      },
      unsubscribeVisibleTimeRangeChange: (cb: (r: TimeRange | null) => void) => {
        subs.delete(cb)
      },
    }
    createdCharts.push({
      id: (container as HTMLElement).id || '',
      userPan: (from: number, to: number) => {
        range = { from, to }
        fire(range)
      },
      getRange: () => ({ ...range }),
    })
    return api
  },
  ColorType: { Solid: 'solid' },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 },
}))

const candles = Array.from({ length: 60 }, (_, i) => {
  const close = 0.09 + i * 0.0005
  return {
    time: 1700000000 + i * 86400,
    open: close - 0.001,
    high: close + 0.001,
    low: close - 0.001,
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

const basePosition = {
  id: 'pos-1',
  bot_id: null,
  product_id: 'ALGO-USDC',
  direction: 'long',
  average_buy_price: 0.1006,
  total_base_acquired: 10,
  total_quote_spent: 1.006,
  opened_at: new Date(1700000000 * 1000).toISOString(),
} as never

function makeClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } })
}

async function mountModal(position: never) {
  const { default: LightweightChartModal } = await import('./LightweightChartModal')
  let refreshChart: (() => Promise<void>) | undefined
  await act(async () => {
    const tree = render(
      <QueryClientProvider client={makeClient()}>
        <LightweightChartModal
          isOpen
          onClose={() => {}}
          symbol="ALGO-USDC"
          position={position}
        />
      </QueryClientProvider>
    )
    refreshChart = async () => {
      await act(async () => {
        tree.rerender(
          <QueryClientProvider client={makeClient()}>
            <LightweightChartModal
              isOpen
              onClose={() => {}}
              symbol="ALGO-USDC"
              position={{ ...basePosition, total_quote_spent: 1.007 } as never}
            />
          </QueryClientProvider>
        )
      })
    }
  })
  await waitFor(() =>
    expect(viewportCalls.fitContent).toBeGreaterThan(0)
  )
  return { refreshChart: refreshChart! }
}

// The main chart is created first; oscillator sub-panels follow.
const mainChart = () => createdCharts[0]

function addRSI() {
  fireEvent.click(screen.getByText(/indicators \(\d+\)/i))
  fireEvent.click(screen.getByText('Relative Strength Index (RSI)'))
}

describe('LightweightChartModal viewport', () => {
  beforeEach(() => {
    localStorage.clear()
    createdCharts.length = 0
    viewportCalls.fitContent = 0
    viewportCalls.scrollToRealTime = 0
    viewportCalls.setData = 0
  })

  test('a manual pan survives a position refresh', async () => {
    const { refreshChart } = await mountModal({ ...basePosition })
    const fitsAfterLoad = viewportCalls.fitContent
    const setsAfterLoad = viewportCalls.setData

    mainChart().userPan(0, 50)

    await refreshChart()
    await waitFor(() =>
      expect(viewportCalls.setData).toBeGreaterThan(setsAfterLoad)
    )

    expect(viewportCalls.fitContent).toBe(fitsAfterLoad)
    expect(mainChart().getRange()).toEqual({ from: 0, to: 50 })
  })

  test('the RSI sub-panel tracks the main chart instead of refitting', async () => {
    const { refreshChart } = await mountModal({ ...basePosition })
    addRSI()
    const sub = await waitFor(() => {
      const found = createdCharts.slice(1)[0]
      expect(found).toBeDefined()
      return found!
    })

    // Pan the main chart: the sub-panel follows through the subscription.
    mainChart().userPan(10, 60)
    await waitFor(() => expect(sub.getRange()).toEqual({ from: 10, to: 60 }))

    // A data refresh keeps both panels aligned where the user put them.
    const setsAfterPan = viewportCalls.setData
    await refreshChart()
    await waitFor(() =>
      expect(viewportCalls.setData).toBeGreaterThan(setsAfterPan)
    )
    expect(mainChart().getRange()).toEqual({ from: 10, to: 60 })
    expect(sub.getRange()).toEqual({ from: 10, to: 60 })
  })

  test('an RSI sub-panel added after a pan starts aligned with it', async () => {
    await mountModal({ ...basePosition })

    // The user pans first, while no sub-panel exists yet.
    mainChart().userPan(10, 60)

    // Then they add RSI: the new panel must open on the same view,
    // not the library default window.
    addRSI()
    const sub = await waitFor(() => {
      const found = createdCharts.slice(1)[0]
      expect(found).toBeDefined()
      return found!
    })
    expect(sub.getRange()).toEqual({ from: 10, to: 60 })
  })

  test('a removed RSI sub-panel stops tracking the main chart', async () => {
    await mountModal({ ...basePosition })
    addRSI()
    const sub = await waitFor(() => {
      const found = createdCharts.slice(1)[0]
      expect(found).toBeDefined()
      return found!
    })

    // Pan the main chart: the sub-panel follows through the subscription.
    mainChart().userPan(10, 60)
    await waitFor(() => expect(sub.getRange()).toEqual({ from: 10, to: 60 }))

    // Toggle RSI off through the picker: the chart is removed and its
    // main-chart subscription must go with it.
    fireEvent.click(screen.getByText(/indicators \(\d+\)/i))
    fireEvent.click(screen.getByRole('button', { name: /Relative Strength Index \(RSI\)/ }))
    await waitFor(() => expect(screen.getByText(/indicators \(0\)/i)).toBeDefined())

    // A later pan must not reach the removed panel.
    mainChart().userPan(20, 70)
    await waitFor(() => expect(mainChart().getRange()).toEqual({ from: 20, to: 70 }))
    expect(sub.getRange()).toEqual({ from: 10, to: 60 })
  })
})
