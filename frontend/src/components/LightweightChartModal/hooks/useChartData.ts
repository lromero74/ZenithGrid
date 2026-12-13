import { fetchPublicCandles } from '../../../services/publicCandles'
import { useEffect, useState, useRef } from 'react'
import { Time } from 'lightweight-charts'
import { isCanceledRequest } from '../../../utils/apiError'

import type { CandleData } from '../../../utils/indicators/types'

/**
 * Hook for fetching and managing candle data from the API
 */
export function useChartData(
  isOpen: boolean,
  symbol: string,
  timeframe: string
): {
  chartData: CandleData[]
  candleDataRef: React.MutableRefObject<CandleData[]>
} {
  const [chartData, setChartData] = useState<CandleData[]>([])
  const candleDataRef = useRef<CandleData[]>([])

  useEffect(() => {
    if (!isOpen || !symbol) return

    const controller = new AbortController()
    let cancelled = false
    const fetchCandles = async () => {
      try {
        const history = await fetchPublicCandles({
          product_id: symbol,
          granularity: timeframe,
          limit: 1000,
        }, controller.signal)
        if (cancelled) return

        const candles = history.candles || []
        const formattedCandles = candles
          .map((c: CandleData & { start?: string }) => {
            // Convert to Unix timestamp (seconds)
            let timestamp: number
            if (typeof c.time === 'number') {
              timestamp = c.time
            } else if (c.start) {
              timestamp = Math.floor(new Date(c.start).getTime() / 1000)
            } else if (typeof c.time === 'string') {
              timestamp = Math.floor(new Date(c.time).getTime() / 1000)
            } else {
              timestamp = 0  // Fallback, will be filtered out
            }

            return {
              time: timestamp as Time,
              open: parseFloat(String(c.open)),
              high: parseFloat(String(c.high)),
              low: parseFloat(String(c.low)),
              close: parseFloat(String(c.close)),
              volume: parseFloat(String(c.volume ?? 0)),
            }
          })
          .filter((c: CandleData) =>
            (c.time as number) > 0 &&
            !isNaN(c.open) &&
            !isNaN(c.high) &&
            !isNaN(c.low) &&
            !isNaN(c.close)
          )
          .sort((a: CandleData, b: CandleData) => (a.time as number) - (b.time as number))

        if (cancelled) return
        candleDataRef.current = formattedCandles
        setChartData(formattedCandles)
      } catch (error) {
        if (cancelled || isCanceledRequest(error)) return
        console.error('Error fetching candles:', error)
      }
    }

    fetchCandles()
    return () => { cancelled = true; controller.abort() }
  }, [isOpen, symbol, timeframe])

  return {
    chartData,
    candleDataRef,
  }
}
