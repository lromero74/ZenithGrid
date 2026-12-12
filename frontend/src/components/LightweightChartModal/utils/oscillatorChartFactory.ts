import { createChart, ColorType, IChartApi, Time, TimeRangeChangeEventHandler } from 'lightweight-charts'
import React from 'react'

/**
 * Factory function to create and manage oscillator charts (RSI, MACD, Stochastic)
 * Eliminates code duplication by providing a reusable chart creation pattern
 */
export function createOscillatorChart(
  containerRef: React.RefObject<HTMLDivElement | null>,
  mainChartRef: React.RefObject<IChartApi | null>,
  isCleanedUp: React.MutableRefObject<boolean>
): {
  chartInstance: IChartApi | null
  cleanup: () => void
  syncTimeScale: () => void
} {
  if (!containerRef.current || isCleanedUp.current) {
    return {
      chartInstance: null,
      cleanup: () => {},
      syncTimeScale: () => {}
    }
  }

  // Create oscillator chart with consistent styling
  const chart = createChart(containerRef.current, {
    layout: {
      background: { type: ColorType.Solid, color: '#0f172a' },
      textColor: '#94a3b8',
    },
    grid: {
      vertLines: { color: '#1e293b' },
      horzLines: { color: '#1e293b' },
    },
    width: containerRef.current.clientWidth,
    height: 120,
    timeScale: {
      timeVisible: true,
      borderColor: '#334155',
      fixLeftEdge: true,
      fixRightEdge: true,
    },
    rightPriceScale: {
      borderColor: '#334155',
      minimumWidth: 100,
    },
    handleScroll: false,
    handleScale: false,
  })

  // The main-chart subscription outlives this sub-chart: removing the
  // chart does not unsubscribe it, so cleanup must do both (in that
  // order) or every later pan hits a removed panel.
  let unsubscribeMain: (() => void) | null = null

  // Set up time scale synchronization with main chart: start aligned with
  // the main chart's current view (not the library default window), then
  // track its pans and zooms one-way (sub-panels are not directly
  // pannable: handleScroll/handleScale are off).
  const syncTimeScale = () => {
    if (mainChartRef.current) {
      const mainChart = mainChartRef.current
      const mainRange = mainChart.timeScale().getVisibleRange()
      if (mainRange) {
        try {
          chart.timeScale().setVisibleRange(mainRange)
        } catch {
          // Chart may not have data yet
        }
      }
      const handler: TimeRangeChangeEventHandler<Time> = (timeRange) => {
        if (timeRange) {
          try {
            chart.timeScale().setVisibleRange(timeRange)
          } catch {
            // Chart may have been removed
          }
        }
      }
      mainChart.timeScale().subscribeVisibleTimeRangeChange(handler)
      unsubscribeMain = () => {
        try {
          mainChart.timeScale().unsubscribeVisibleTimeRangeChange(handler)
        } catch {
          // Already unsubscribed
        }
      }
    }
  }

  // Cleanup function: drop the main-chart subscription first, then remove
  // the chart. Idempotent: safe to call on an already-cleaned chart.
  const cleanup = () => {
    if (unsubscribeMain) {
      unsubscribeMain()
      unsubscribeMain = null
    }
    try {
      chart.remove()
    } catch {
      // Chart may have already been removed
    }
  }

  return {
    chartInstance: chart,
    cleanup,
    syncTimeScale
  }
}
