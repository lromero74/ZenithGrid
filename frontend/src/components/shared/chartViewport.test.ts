import { describe, test, expect, vi } from 'vitest'
import {
  createViewportMemory,
  respectUserViewport,
  syncVisibleRangeToAll,
} from './chartViewport'

function makeTimeScale(initial: { from: number; to: number } | null = null) {
  let range = initial
  return {
    calls: { fitContent: 0, scrollToRealTime: 0 },
    setRange(from: number, to: number) {
      range = { from, to }
    },
    timeScale: {
      fitContent: () => {},
      scrollToRealTime: () => {},
      getVisibleLogicalRange: () => (range ? { ...range } : null),
    },
  }
}

function wire(mock: ReturnType<typeof makeTimeScale>) {
  mock.timeScale.fitContent = () => {
    mock.calls.fitContent += 1
    mock.setRange(0, 99)
  }
  mock.timeScale.scrollToRealTime = () => {
    mock.calls.scrollToRealTime += 1
    mock.setRange(0, 99)
  }
  return mock.timeScale
}

describe('respectUserViewport', () => {
  test('fits on first load', () => {
    const mock = makeTimeScale()
    const memory = createViewportMemory()
    respectUserViewport(wire(mock), 'BTC|15m|cdl', memory)
    expect(mock.calls.fitContent).toBe(1)
    expect(mock.calls.scrollToRealTime).toBe(0)
    expect(memory.fitKey).toBe('BTC|15m|cdl')
  })

  test('follows realtime while the user has not touched the viewport', () => {
    const mock = makeTimeScale()
    const memory = createViewportMemory()
    const ts = wire(mock)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    expect(mock.calls.fitContent).toBe(1)
    expect(mock.calls.scrollToRealTime).toBe(1)
  })

  test('a manual pan disables following until the next identity change', () => {
    const mock = makeTimeScale()
    const memory = createViewportMemory()
    const ts = wire(mock)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    // The user drags the chart left; the mock no longer reports our range.
    mock.setRange(0, 50)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    expect(mock.calls.fitContent).toBe(1)
    expect(mock.calls.scrollToRealTime).toBe(0)
  })

  test('a manual zoom disables following too', () => {
    const mock = makeTimeScale()
    const memory = createViewportMemory()
    const ts = wire(mock)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    mock.setRange(20, 80)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    expect(mock.calls.fitContent).toBe(1)
    expect(mock.calls.scrollToRealTime).toBe(0)
  })

  test('an identity change refits even after a pan', () => {
    const mock = makeTimeScale()
    const memory = createViewportMemory()
    const ts = wire(mock)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    mock.setRange(0, 50)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    respectUserViewport(ts, 'BTC|1h|cdl', memory)
    expect(mock.calls.fitContent).toBe(2)
    // Refit restores follow mode for the new dataset.
    respectUserViewport(ts, 'BTC|1h|cdl', memory)
    expect(mock.calls.scrollToRealTime).toBe(1)
  })

  test('a null range never crashes and never follows', () => {
    const memory = createViewportMemory()
    const ts = {
      fitContent: vi.fn(),
      scrollToRealTime: vi.fn(),
      getVisibleLogicalRange: () => null,
    }
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    expect(ts.fitContent).toHaveBeenCalledTimes(1)
    respectUserViewport(ts, 'BTC|15m|cdl', memory)
    expect(ts.scrollToRealTime).not.toHaveBeenCalled()
  })
})

describe('syncVisibleRangeToAll', () => {
  function chartStub() {
    const ranges: { from: unknown; to: unknown }[] = []
    return {
      ranges,
      timeScale: () => ({
        setVisibleRange: (range: { from: unknown; to: unknown }) => {
          ranges.push(range)
        },
      }),
    }
  }

  test('copies the source range to every other chart', () => {
    const main = chartStub()
    const rsi = chartStub()
    const macd = chartStub()
    const charts = new Map([
      ['main', main],
      ['rsi', rsi],
      ['macd', macd],
    ])
    syncVisibleRangeToAll('main', { from: 10, to: 50 }, charts)
    expect(main.ranges).toEqual([])
    expect(rsi.ranges).toEqual([{ from: 10, to: 50 }])
    expect(macd.ranges).toEqual([{ from: 10, to: 50 }])
  })

  test('a null range syncs nothing', () => {
    const main = chartStub()
    const rsi = chartStub()
    const charts = new Map([
      ['main', main],
      ['rsi', rsi],
    ])
    syncVisibleRangeToAll('main', null, charts)
    expect(rsi.ranges).toEqual([])
  })

  test('a chart with no data yet is skipped, not fatal', () => {
    const main = chartStub()
    const broken = {
      timeScale: () => ({
        setVisibleRange: () => {
          throw new Error('no data')
        },
      }),
    }
    const charts = new Map([
      ['main', main],
      ['broken', broken],
    ])
    expect(() =>
      syncVisibleRangeToAll('main', { from: 10, to: 50 }, charts)
    ).not.toThrow()
  })
})
