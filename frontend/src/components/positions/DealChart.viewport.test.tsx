/**
 * Viewport regression: a manual pan on the deal chart must survive data
 * refreshes. Previously the data effect called `fitContent()` on every
 * refresh (new position object, new trades, …), so any user pan snapped
 * back to the full range as soon as an update arrived. Opening the chart
 * still frames everything; only a manual pan is respected.
 */
import { describe, test, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Controlled by the test to simulate what the user sees; the mock chart
// writes it on programmatic viewport changes, the test writes it to pan.
const viewport = { from: 0, to: 99 }
const viewportCalls = { fitContent: 0, scrollToRealTime: 0, setData: 0 }

const createdCharts: {
  id: string
  fire: (range: { from: number; to: number }) => void
  setRange: (from: number, to: number) => void
  getRange: () => { from: number; to: number }
  userPan: (from: number, to: number) => void
  sets: () => number
}[] = []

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
    let range = { from: 0, to: 99 }
    let sets = 0
    const subs = new Set<(r: { from: number; to: number } | null) => void>()
    const fire = (r: { from: number; to: number }) => {
      subs.forEach((cb) => cb({ ...r }))
    }
    const api = {
      addCandlestickSeries: seriesStub,
      addBarSeries: seriesStub,
      addLineSeries: seriesStub,
      addAreaSeries: seriesStub,
      addBaselineSeries: seriesStub,
      removeSeries: () => {},
      remove: () => {},
      applyOptions: () => {},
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
      setVisibleRange: (r: { from: number; to: number }) => {
        sets += 1
        range = { from: r.from, to: r.to }
        fire(range)
      },
      subscribeVisibleTimeRangeChange: (cb: (r: { from: number; to: number } | null) => void) => {
        subs.add(cb)
      },
      unsubscribeVisibleTimeRangeChange: (cb: (r: { from: number; to: number } | null) => void) => {
        subs.delete(cb)
      },
    }
    createdCharts.push({
      id: (container as HTMLElement).id || '',
      fire,
      setRange: (from: number, to: number) => {
        range = { from, to }
      },
      // Simulates a user pan/zoom: moves the range AND notifies
      // subscribers, exactly like the real chart does on gesture.
      userPan: (from: number, to: number) => {
        range = { from, to }
        fire(range)
      },
      getRange: () => ({ ...range }),
      sets: () => sets,
    })
    return api
  },
  ColorType: { Solid: 'solid' },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 },
}))

const mainChart = () => createdCharts[0]
const subCharts = () => createdCharts.slice(1)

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

async function mountChart(position: never) {
  const { DealChart } = await import('./DealChart')
  let tree: ReturnType<typeof render> | undefined
  await act(async () => {
    tree = render(
      <QueryClientProvider client={makeClient()}>
        <DealChart position={position} productId="ALGO-USDC" currentPrice={0.104} />
      </QueryClientProvider>
    )
  })
  await waitFor(() =>
    expect(viewportCalls.fitContent).toBeGreaterThan(0)
  )
  async function refreshChart() {
    await act(async () => {
      tree!.rerender(
      <QueryClientProvider client={makeClient()}>
        <DealChart
          position={{ ...basePosition, total_quote_spent: 1.007 } as never}
          productId="ALGO-USDC"
          currentPrice={0.105}
        />
      </QueryClientProvider>
      )
    })
  }
  return { refreshChart }
}

function seedRSI() {
  localStorage.setItem(
    'deal-chart-settings',
    JSON.stringify({
      indicators: [
        {
          id: 'rsi-1',
          name: 'Relative Strength Index (RSI)',
          type: 'rsi',
          enabled: true,
          settings: { period: 14 },
        },
      ],
    })
  )
}

describe('DealChart viewport', () => {
  beforeEach(() => {
    localStorage.clear()
    createdCharts.length = 0
    viewport.from = 0
    viewport.to = 99
    viewportCalls.fitContent = 0
    viewportCalls.scrollToRealTime = 0
    viewportCalls.setData = 0
  })

  test('opening the chart frames all data', async () => {
    await mountChart({ ...basePosition })
    expect(viewportCalls.fitContent).toBeGreaterThan(0)
  })

  test('a manual pan survives a data refresh', async () => {
    const { refreshChart } = await mountChart({ ...basePosition })
    const fitsAfterLoad = viewportCalls.fitContent
    const setsAfterLoad = viewportCalls.setData

    // The user drags the chart left to inspect history.
    mainChart().userPan(0, 50)

    // A live update arrives (new position object identity).
    await refreshChart()
    // Let the refresh land.
    await waitFor(() =>
      expect(viewportCalls.setData).toBeGreaterThan(setsAfterLoad)
    )

    expect(viewportCalls.fitContent).toBe(fitsAfterLoad)
    expect(viewportCalls.scrollToRealTime).toBe(0)
    // And the user is still looking where they panned.
    expect(mainChart().getRange()).toEqual({ from: 0, to: 50 })
  })

  test('an untouched chart follows live data instead of refitting', async () => {
    const { refreshChart } = await mountChart({ ...basePosition })
    const fitsAfterLoad = viewportCalls.fitContent
    const setsAfterLoad = viewportCalls.setData

    await refreshChart()
    await waitFor(() =>
      expect(viewportCalls.setData).toBeGreaterThan(setsAfterLoad)
    )

    expect(viewportCalls.fitContent).toBe(fitsAfterLoad)
    expect(viewportCalls.scrollToRealTime).toBeGreaterThan(0)
  })

  test('switching chart type reframes the data', async () => {
    await mountChart({ ...basePosition })
    const fitsAfterLoad = viewportCalls.fitContent

    fireEvent.click(screen.getByTitle('Line'))

    await waitFor(() =>
      expect(viewportCalls.fitContent).toBeGreaterThan(fitsAfterLoad)
    )
  })

  test('panning the main chart moves the indicator sub-panels with it', async () => {
    seedRSI()
    const { refreshChart } = await mountChart({ ...basePosition })
    await waitFor(() => expect(subCharts().length).toBeGreaterThan(0))
    const sub = subCharts()[0]
    const setsAfterLoad = viewportCalls.setData

    mainChart().userPan(10, 60)

    await waitFor(() => expect(sub.getRange()).toEqual({ from: 10, to: 60 }))

    // A refresh must not snap either panel back.
    await refreshChart()
    await waitFor(() =>
      expect(viewportCalls.setData).toBeGreaterThan(setsAfterLoad)
    )
    expect(mainChart().getRange()).toEqual({ from: 10, to: 60 })
    expect(sub.getRange()).toEqual({ from: 10, to: 60 })
  })

  test('panning a sub-panel moves the main chart with it', async () => {
    seedRSI()
    await mountChart({ ...basePosition })
    await waitFor(() => expect(subCharts().length).toBeGreaterThan(0))
    const sub = subCharts()[0]

    sub.userPan(5, 55)

    await waitFor(() =>
      expect(mainChart().getRange()).toEqual({ from: 5, to: 55 })
    )
  })

  test('a removed sub-panel stops receiving pans', async () => {
    seedRSI()
    const { refreshChart } = await mountChart({ ...basePosition })
    await waitFor(() => expect(subCharts().length).toBeGreaterThan(0))
    const sub = subCharts()[0]

    // Pan with the sub-panel present: it follows.
    mainChart().userPan(10, 60)
    await waitFor(() => expect(sub.getRange()).toEqual({ from: 10, to: 60 }))
    const setsAfterFollow = sub.sets()
    expect(setsAfterFollow).toBeGreaterThan(0)

    // Remove the indicator through its chip button.
    fireEvent.click(
      screen.getByRole('button', { name: 'Remove Relative Strength Index (RSI)' })
    )
    await refreshChart()

    // A later pan must not reach the removed panel.
    mainChart().userPan(20, 70)
    await waitFor(() => expect(mainChart().getRange()).toEqual({ from: 20, to: 70 }))
    expect(sub.sets()).toBe(setsAfterFollow)
  })

  test('a sub-panel added later starts aligned with the panned main chart', async () => {
    const { refreshChart } = await mountChart({ ...basePosition })
    await refreshChart()

    // The user pans first, while no sub-panel exists yet.
    mainChart().userPan(10, 60)

    // Then they add RSI: the new panel must open on the same view,
    // not the library default window.
    fireEvent.click(screen.getByText('Indicators'))
    fireEvent.click(screen.getByText('Relative Strength Index (RSI)'))

    await waitFor(() => expect(subCharts().length).toBeGreaterThan(0))
    expect(subCharts()[0].getRange()).toEqual({ from: 10, to: 60 })
  })
})
