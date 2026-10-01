import type { IChartApi, ISeriesApi, LineData, SeriesType, Time } from 'lightweight-charts'
import { LineStyle } from 'lightweight-charts'
import {
  calculateATR,
  calculateMACD,
  calculateRSI,
  calculateStochastic,
} from '../../utils/indicators'
import type { CandleData, IndicatorConfig } from '../../utils/indicators/types'

function toLineData(
  candles: CandleData[],
  values: (number | null)[]
): LineData[] {
  const data: LineData[] = []
  candles.forEach((c, i) => {
    if (values[i] !== null) {
      data.push({ time: c.time as Time, value: values[i]! })
    }
  })
  return data
}

/**
 * Draw one oscillator indicator (RSI, MACD, Stochastic, ATR) into its
 * dedicated sub-panel chart. Returns the created series so callers can
 * remove them on re-render. Pure drawing — no React, no refs.
 */
export function renderOscillatorSeries(
  indicatorChart: IChartApi,
  candles: CandleData[],
  closes: number[],
  indicator: IndicatorConfig
): ISeriesApi<SeriesType>[] {
  const settings = indicator.settings as Record<string, unknown>
  const num = (key: string, fallback: number): number =>
    (settings[key] as number) || fallback
  const color = (key: string, fallback: string): string =>
    (settings[key] as string) || fallback

  if (indicator.type === 'rsi') {
    const period = num('period', 14)
    const series = indicatorChart.addLineSeries({
      color: color('color', '#2196F3'),
      lineWidth: 2,
      title: `RSI(${period})`,
    })
    series.setData(toLineData(candles, calculateRSI(closes, period)))
    const band = (value: number, title: string) => {
      const line = indicatorChart.addLineSeries({
        color: '#787B86',
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        title,
      })
      line.setData(
        candles.map((c) => ({ time: c.time as Time, value }))
      )
      return line
    }
    const overbought = band(num('overbought', 70), 'Overbought')
    const oversold = band(num('oversold', 30), 'Oversold')
    return [series, overbought, oversold]
  }

  if (indicator.type === 'macd') {
    const { macd, signal, histogram } = calculateMACD(
      closes,
      num('fastPeriod', 12),
      num('slowPeriod', 26),
      num('signalPeriod', 9)
    )
    const macdSeries = indicatorChart.addLineSeries({
      color: color('macdColor', '#2196F3'),
      lineWidth: 2,
      title: 'MACD',
    })
    macdSeries.setData(toLineData(candles, macd))
    const signalSeries = indicatorChart.addLineSeries({
      color: color('signalColor', '#FF5722'),
      lineWidth: 1,
      title: 'Signal',
    })
    signalSeries.setData(toLineData(candles, signal))
    const histogramSeries = indicatorChart.addHistogramSeries({
      color: color('histogramColor', '#4CAF50'),
      title: 'Histogram',
    })
    histogramSeries.setData(toLineData(candles, histogram))
    return [macdSeries, signalSeries, histogramSeries]
  }

  if (indicator.type === 'stochastic') {
    const highs = candles.map((c) => c.high)
    const lows = candles.map((c) => c.low)
    const { k, d } = calculateStochastic(
      highs,
      lows,
      closes,
      num('kPeriod', 14),
      num('dPeriod', 3)
    )
    const kSeries = indicatorChart.addLineSeries({
      color: color('kColor', '#2196F3'),
      lineWidth: 2,
      title: '%K',
    })
    kSeries.setData(toLineData(candles, k))
    const dSeries = indicatorChart.addLineSeries({
      color: color('dColor', '#FF5722'),
      lineWidth: 1,
      title: '%D',
    })
    dSeries.setData(toLineData(candles, d))
    return [kSeries, dSeries]
  }

  if (indicator.type === 'atr') {
    const period = num('period', 14)
    const highs = candles.map((c) => c.high)
    const lows = candles.map((c) => c.low)
    const series = indicatorChart.addLineSeries({
      color: color('color', '#F59E0B'),
      lineWidth: 2,
      title: `ATR(${period})`,
    })
    series.setData(
      toLineData(candles, calculateATR(highs, lows, closes, period))
    )
    return [series]
  }

  return []
}
