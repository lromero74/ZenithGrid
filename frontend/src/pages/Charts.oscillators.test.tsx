import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import Charts from './Charts'

const candles = Array.from({ length: 40 }, (_, i) => ({
  time: 1700000000 + i * 60, open: 100 + i, high: 102 + i, low: 99 + i, close: 101 + i,
}))
let visible = true
const plotted = new Map<string, unknown[]>()
const mainData = vi.fn()
const lastUpdateRef = { current: '' }
const syncCallbacksRef = { current: new Map() }
const chart = {
  addLineSeries: ({ title }: { title: string }) => ({
    setData: (rows: unknown[]) => plotted.set(title, rows),
  }),
  removeSeries: vi.fn(), remove: vi.fn(),
  timeScale: () => ({
    fitContent: vi.fn(), subscribeVisibleTimeRangeChange: vi.fn(),
    unsubscribeVisibleTimeRangeChange: vi.fn(),
  }),
}

vi.mock('../contexts/AccountContext', () => ({ useAccount: () => ({}) }))
vi.mock('../utils/chartLib', () => ({
  loadChartLib: async () => ({ createChart: () => chart, ColorType: { Solid: 'solid' } }),
}))
vi.mock('./charts/hooks/useChartManagement', () => ({
  useChartManagement: () => ({
    chartRef: { current: chart }, chartReady: true, isCleanedUpRef: { current: false },
    mainSeriesRef: { current: { setData: mainData } },
    volumeSeriesRef: { current: { setData: vi.fn() } },
    syncCallbacksRef, syncAllChartsToRange: vi.fn(),
  }),
}))
vi.mock('./charts/hooks/useChartsData', () => ({
  useChartsData: () => ({
    TRADING_PAIRS: [], dataVersion: 1, lastUpdateRef,
    candleDataRef: { current: candles }, latestCandle: visible ? candles.at(-1) : undefined,
  }),
}))

afterEach(() => {
  visible = true
  localStorage.clear()
  lastUpdateRef.current = ''
  plotted.clear()
  mainData.mockClear()
})

test.each([
  ['Average True Range (ATR)', ['ATR(14)']],
  ['Stochastic Oscillator', ['%K(14)', '%D(3)']],
] as const)('adding %s draws existing history immediately', async (name, lines) => {
  render(<Charts />)
  fireEvent.click(screen.getByRole('button', { name: 'Indicators' }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name })) })
  for (const line of lines) {
    expect(plotted.get(line)?.at(-1)).toMatchObject({ time: candles.at(-1)!.time })
  }
})

test('restores both saved panels when candles arrive before the library', async () => {
  localStorage.setItem('chart-indicators', JSON.stringify([
    { id: 'a', type: 'atr', enabled: true, settings: { period: 14 } },
    { id: 'b', type: 'stochastic', enabled: true, settings: { kPeriod: 14, dPeriod: 3 } },
  ]))
  await act(async () => { render(<Charts />) })
  expect([...plotted.keys()]).toEqual(['ATR(14)', '%K(14)', '%D(3)'])
})

test('unmounting before panel creation avoids a late draw', async () => {
  localStorage.setItem('chart-indicators', JSON.stringify([
    { id: 'a', type: 'atr', enabled: true, settings: { period: 14 } },
  ]))
  const view = render(<Charts />)
  view.unmount()
  await act(async () => {})
  expect(plotted.size).toBe(0)
})

test('waits for saved panels to be visible when candles arrive after the library', async () => {
  localStorage.setItem('chart-indicators', JSON.stringify([
    { id: 'a', type: 'atr', enabled: true, settings: { period: 14 } },
  ]))
  visible = false
  const view = render(<Charts />)
  await act(async () => {})
  expect(plotted.size).toBe(0)
  visible = true
  await act(async () => { view.rerender(<Charts />) })
  expect([...plotted.keys()]).toEqual(['ATR(14)'])
})
