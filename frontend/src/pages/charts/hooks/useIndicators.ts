import { useEffect, useRef, useState, MutableRefObject } from 'react'
import type { IChartApi, ISeriesApi, Time, LineData, HistogramData, Range, SeriesType } from 'lightweight-charts'
import { loadChartLib } from '../../../utils/chartLib'
import {
  calculateSMA,
  calculateEMA,
  calculateRSI,
  calculateMACD,
  calculateBollingerBands,
  calculateStochastic,
  calculateATR,
  AVAILABLE_INDICATORS,
  isOscillatorIndicator,
  type CandleData,
  type IndicatorSettings
} from '../../../utils/indicators'
import type { IndicatorConfig } from '../../../components/charts'
import { getPriceFormat } from '../helpers'

// lightweight-charts has no public API to attach the resize listener to a chart,
// so we stash it on the instance to detach it on cleanup.
type ChartWithResize = IChartApi & { __resizeHandler?: () => void }

interface UseIndicatorsProps {
  panelsVisible: boolean
  chartRef: MutableRefObject<IChartApi | null>
  selectedPair: string
  indicatorChartsRef: MutableRefObject<Map<string, IChartApi>>
  syncAllChartsToRange: (sourceChartId: string, timeRange: Range<Time> | null) => void
  syncCallbacksRef: MutableRefObject<Map<string, (timeRange: Range<Time> | null) => void>>
}

export function useIndicators({
  panelsVisible,
  chartRef,
  selectedPair,
  indicatorChartsRef,
  syncAllChartsToRange,
  syncCallbacksRef,
}: UseIndicatorsProps) {
  const [indicators, setIndicators] = useState<IndicatorConfig[]>(() => {
    // Load saved indicators from localStorage
    try {
      const saved = localStorage.getItem('chart-indicators')
      if (saved) {
        return JSON.parse(saved)
      }
    } catch (e) {
      console.error('Failed to load saved indicators:', e)
    }
    return []
  })
  const [showIndicatorModal, setShowIndicatorModal] = useState(false)
  const [indicatorSearch, setIndicatorSearch] = useState('')
  const [editingIndicator, setEditingIndicator] = useState<IndicatorConfig | null>(null)

  const indicatorSeriesRef = useRef<Map<string, ISeriesApi<SeriesType>[]>>(new Map())

  // Save indicators to localStorage
  useEffect(() => {
    try {
      localStorage.setItem('chart-indicators', JSON.stringify(indicators))
    } catch (e) {
      console.error('Failed to save indicators:', e)
    }
  }, [indicators])

  // Add indicator
  const addIndicator = (indicatorType: string) => {
    const template = AVAILABLE_INDICATORS.find(i => i.id === indicatorType)
    if (!template) return

    const newIndicator: IndicatorConfig = {
      id: `${indicatorType}-${Date.now()}`,
      name: template.name,
      type: indicatorType,
      enabled: true,
      settings: { ...template.defaultSettings },
      series: []
    }

    setIndicators(prev => [...prev, newIndicator])
    setShowIndicatorModal(false)
  }

  // Remove indicator
  const removeIndicator = (indicatorId: string) => {
    // Remove series from charts
    const series = indicatorSeriesRef.current.get(indicatorId)
    if (series) {
      series.forEach(s => {
        try {
          // Try to remove from main chart first
          if (chartRef.current) {
            chartRef.current.removeSeries(s)
          }
        } catch {
          // Series may have already been removed or belongs to indicator chart
        }
      })
      indicatorSeriesRef.current.delete(indicatorId)
    }

    // Remove indicator chart if it exists
    const indicatorChart = indicatorChartsRef.current.get(indicatorId)
    if (indicatorChart) {
      try {
        indicatorChart.remove()
      } catch {
        // Chart may have already been removed
      }
      indicatorChartsRef.current.delete(indicatorId)
    }

    setIndicators(prev => prev.filter(i => i.id !== indicatorId))
  }

  // Update indicator settings
  const updateIndicatorSettings = (indicatorId: string, newSettings: IndicatorSettings) => {
    setIndicators(prev =>
      prev.map(ind =>
        ind.id === indicatorId ? { ...ind, settings: { ...ind.settings, ...newSettings } } : ind
      )
    )
    setEditingIndicator(null)
  }

  // Render indicators
  const renderIndicators = (candles: CandleData[]) => {
    if (!chartRef.current || !candles.length) {
      return
    }

    const priceFormat = getPriceFormat(selectedPair)

    const closes = candles.map(c => c.close)
    const highs = candles.map(c => c.high)
    const lows = candles.map(c => c.low)

    indicators.forEach(indicator => {
      if (!indicator.enabled) return

      // Remove old series for this indicator
      const oldSeries = indicatorSeriesRef.current.get(indicator.id)
      if (oldSeries && oldSeries.length > 0) {
        oldSeries.forEach(series => {
          if (!series) return

          try {
            if (isOscillatorIndicator(indicator.type)) {
              // Remove from indicator's specific chart
              const indicatorChart = indicatorChartsRef.current.get(indicator.id)
              if (indicatorChart) {
                indicatorChart.removeSeries(series)
              }
            } else {
              // Remove from main chart
              if (chartRef.current) {
                chartRef.current.removeSeries(series)
              }
            }
          } catch {
            // Series may have already been removed, ignore
          }
        })
        // Clear the old series from the ref
        indicatorSeriesRef.current.delete(indicator.id)
      }

      const newSeries: ISeriesApi<SeriesType>[] = []

      if (indicator.type === 'sma') {
        const smaValues = calculateSMA(closes, indicator.settings.period ?? 20)
        const smaData: LineData<Time>[] = []
        candles.forEach((c, i) => {
          if (smaValues[i] !== null) {
            smaData.push({ time: c.time as Time, value: smaValues[i]! })
          }
        })
        const series = chartRef.current!.addLineSeries({
          color: indicator.settings.color,
          lineWidth: 2,
          title: `SMA(${indicator.settings.period})`,
          priceFormat: priceFormat,
        })
        series.setData(smaData)
        newSeries.push(series)
      }

      if (indicator.type === 'ema') {
        const emaValues = calculateEMA(closes, indicator.settings.period ?? 12)
        const emaData: LineData<Time>[] = []
        candles.forEach((c, i) => {
          if (emaValues[i] !== null) {
            emaData.push({ time: c.time as Time, value: emaValues[i]! })
          }
        })
        const series = chartRef.current!.addLineSeries({
          color: indicator.settings.color,
          lineWidth: 2,
          title: `EMA(${indicator.settings.period})`,
          priceFormat: priceFormat,
        })
        series.setData(emaData)
        newSeries.push(series)
      }

      if (indicator.type === 'bollinger') {
        const { upper, middle, lower } = calculateBollingerBands(
          closes,
          indicator.settings.period,
          indicator.settings.stdDev
        )

        const upperLineData: LineData<Time>[] = []
        const middleLineData: LineData<Time>[] = []
        const lowerLineData: LineData<Time>[] = []

        candles.forEach((c, i) => {
          if (upper[i] !== null && lower[i] !== null && middle[i] !== null) {
            upperLineData.push({ time: c.time as Time, value: upper[i]! })
            middleLineData.push({ time: c.time as Time, value: middle[i]! })
            lowerLineData.push({ time: c.time as Time, value: lower[i]! })
          }
        })

        const upperLineSeries = chartRef.current!.addLineSeries({
          color: indicator.settings.upperColor,
          lineWidth: 1,
          lastValueVisible: false,
          priceLineVisible: false,
          priceFormat: priceFormat,
        })
        const middleLineSeries = chartRef.current!.addLineSeries({
          color: indicator.settings.middleColor,
          lineWidth: 1,
          lastValueVisible: false,
          priceLineVisible: false,
          priceFormat: priceFormat,
        })
        const lowerLineSeries = chartRef.current!.addLineSeries({
          color: indicator.settings.lowerColor,
          lineWidth: 1,
          lastValueVisible: false,
          priceLineVisible: false,
          priceFormat: priceFormat,
        })

        upperLineSeries.setData(upperLineData)
        middleLineSeries.setData(middleLineData)
        lowerLineSeries.setData(lowerLineData)

        newSeries.push(upperLineSeries, middleLineSeries, lowerLineSeries)
      }

      if (indicator.type === 'rsi') {
        const indicatorChart = indicatorChartsRef.current.get(indicator.id)
        if (!indicatorChart) return

        const rsiValues = calculateRSI(closes, indicator.settings.period)
        const rsiData: LineData<Time>[] = []
        candles.forEach((c, i) => {
          if (rsiValues[i] !== null) {
            rsiData.push({ time: c.time as Time, value: rsiValues[i]! })
          }
        })

        // Add overbought zone shading (70-100)
        const overboughtFillData: LineData<Time>[] = candles.map(c => ({
          time: c.time as Time,
          value: 100,
        }))
        const overboughtFillSeries = indicatorChart.addBaselineSeries({
          baseValue: { type: 'price', price: indicator.settings.overbought },
          topLineColor: 'transparent',
          topFillColor1: '#ef444410',
          topFillColor2: '#ef444408',
          bottomLineColor: 'transparent',
          bottomFillColor1: 'transparent',
          bottomFillColor2: 'transparent',
          lastValueVisible: false,
          priceLineVisible: false,
        })
        overboughtFillSeries.setData(overboughtFillData)

        // Add oversold zone shading (0-30)
        const oversoldFillData: LineData<Time>[] = candles.map(c => ({
          time: c.time as Time,
          value: 0,
        }))
        const oversoldFillSeries = indicatorChart.addBaselineSeries({
          baseValue: { type: 'price', price: indicator.settings.oversold },
          topLineColor: 'transparent',
          topFillColor1: 'transparent',
          topFillColor2: 'transparent',
          bottomLineColor: 'transparent',
          bottomFillColor1: '#10b98108',
          bottomFillColor2: '#10b98110',
          lastValueVisible: false,
          priceLineVisible: false,
        })
        oversoldFillSeries.setData(oversoldFillData)

        const rsiSeries = indicatorChart.addLineSeries({
          color: indicator.settings.color,
          lineWidth: 2,
          title: `RSI(${indicator.settings.period})`,
        })
        rsiSeries.setData(rsiData)

        // Add overbought/oversold reference lines
        const overboughtData: LineData<Time>[] = candles.map(c => ({
          time: c.time as Time,
          value: indicator.settings.overbought ?? 70
        }))
        const oversoldData: LineData<Time>[] = candles.map(c => ({
          time: c.time as Time,
          value: indicator.settings.oversold ?? 30
        }))

        const obSeries = indicatorChart.addLineSeries({
          color: '#ef444440',
          lineWidth: 1,
          lineStyle: 2,
          lastValueVisible: false,
          priceLineVisible: false,
        })
        const osSeries = indicatorChart.addLineSeries({
          color: '#10b98140',
          lineWidth: 1,
          lineStyle: 2,
          lastValueVisible: false,
          priceLineVisible: false,
        })

        obSeries.setData(overboughtData)
        osSeries.setData(oversoldData)

        newSeries.push(overboughtFillSeries, oversoldFillSeries, rsiSeries, obSeries, osSeries)
      }

      if (indicator.type === 'macd') {
        const indicatorChart = indicatorChartsRef.current.get(indicator.id)
        if (!indicatorChart) return

        const { macd, signal, histogram } = calculateMACD(
          closes,
          indicator.settings.fastPeriod,
          indicator.settings.slowPeriod,
          indicator.settings.signalPeriod
        )

        const macdData: LineData<Time>[] = []
        const signalData: LineData<Time>[] = []
        const histogramData: HistogramData<Time>[] = []

        candles.forEach((c, i) => {
          if (macd[i] !== null) {
            macdData.push({ time: c.time as Time, value: macd[i]! })
          }
          if (signal[i] !== null) {
            signalData.push({ time: c.time as Time, value: signal[i]! })
          }
          if (histogram[i] !== null) {
            histogramData.push({
              time: c.time as Time,
              value: histogram[i]!,
              color: histogram[i]! >= 0 ? '#10b981' : '#ef4444'
            })
          }
        })

        const macdSeries = indicatorChart.addLineSeries({
          color: indicator.settings.macdColor,
          lineWidth: 2,
          title: 'MACD',
        })
        const signalSeries = indicatorChart.addLineSeries({
          color: indicator.settings.signalColor,
          lineWidth: 2,
          title: 'Signal',
        })
        const histSeries = indicatorChart.addHistogramSeries({
          title: 'Histogram',
        })

        macdSeries.setData(macdData)
        signalSeries.setData(signalData)
        histSeries.setData(histogramData)

        newSeries.push(macdSeries, signalSeries, histSeries)
      }

      if (indicator.type === 'stochastic') {
        const indicatorChart = indicatorChartsRef.current.get(indicator.id)
        if (!indicatorChart) return

        const { k, d } = calculateStochastic(
          highs,
          lows,
          closes,
          indicator.settings.kPeriod,
          indicator.settings.dPeriod
        )

        const kData: LineData<Time>[] = []
        const dData: LineData<Time>[] = []

        candles.forEach((c, i) => {
          if (k[i] !== null) {
            kData.push({ time: c.time as Time, value: k[i]! })
          }
          if (d[i] !== null) {
            dData.push({ time: c.time as Time, value: d[i]! })
          }
        })

        const kSeries = indicatorChart.addLineSeries({
          color: indicator.settings.kColor,
          lineWidth: 2,
          title: `%K(${indicator.settings.kPeriod})`,
        })
        const dSeries = indicatorChart.addLineSeries({
          color: indicator.settings.dColor,
          lineWidth: 2,
          title: `%D(${indicator.settings.dPeriod})`,
        })

        kSeries.setData(kData)
        dSeries.setData(dData)

        newSeries.push(kSeries, dSeries)
      }

      if (indicator.type === 'atr') {
        const indicatorChart = indicatorChartsRef.current.get(indicator.id)
        if (!indicatorChart) return

        const period = indicator.settings.period ?? 14
        const atrValues = calculateATR(highs, lows, closes, period)
        const atrData: LineData<Time>[] = []
        candles.forEach((c, i) => {
          if (atrValues[i] !== null) {
            atrData.push({ time: c.time as Time, value: atrValues[i]! })
          }
        })

        const atrSeries = indicatorChart.addLineSeries({
          color: indicator.settings.color || '#F59E0B',
          lineWidth: 2,
          title: `ATR(${period})`,
        })
        atrSeries.setData(atrData)
        newSeries.push(atrSeries)
      }

      // Save series to ref
      if (newSeries.length > 0) {
        indicatorSeriesRef.current.set(indicator.id, newSeries)
      }
    })

  }

  // Registering a panel in a ref does not notify the chart data effect.
  const [panelVersion, setPanelVersion] = useState(0)

  // Create and manage charts for oscillator indicators
  useEffect(() => {
    const oscillators = indicators.filter(i => isOscillatorIndicator(i.type))
    let cancelled = false

    // lightweight-charts is imported lazily; by the time oscillators are
    // added the main chart has usually loaded it already, so this resolves
    // from the shared cached import.
    loadChartLib().then(({ createChart, ColorType }) => {
      // Hidden panels measure zero pixels until the first candle arrives.
      if (cancelled || !panelsVisible) return

      let created = false
      oscillators.forEach(indicator => {
      // Check if chart already exists
      if (indicatorChartsRef.current.has(indicator.id)) return

      // Get container element
      const container = document.getElementById(`indicator-chart-${indicator.id}`)
      if (!container) return

      // Create chart
      const chart = createChart(container, {
        layout: {
          background: { type: ColorType.Solid, color: '#1e293b' },
          textColor: '#94a3b8',
        },
        grid: {
          vertLines: { color: '#334155' },
          horzLines: { color: '#334155' },
        },
        rightPriceScale: {
          visible: true,
          autoScale: true,
          borderVisible: true,
          borderColor: '#334155',
        },
        width: container.clientWidth,
        height: 200,
        timeScale: {
          timeVisible: true,
          secondsVisible: false,
          visible: false,
          fixLeftEdge: true,
          fixRightEdge: true,
          rightOffset: 5,
        },
      })

      // Subscribe this indicator chart to sync all charts when it's scrolled/zoomed
      const indicatorSyncCallback = (timeRange: Range<Time> | null) => {
        syncAllChartsToRange(indicator.id, timeRange)
      }
      chart.timeScale().subscribeVisibleTimeRangeChange(indicatorSyncCallback)
      syncCallbacksRef.current.set(indicator.id, indicatorSyncCallback)

      // Handle resize for this indicator chart
      const handleIndicatorResize = () => {
        const currentContainer = document.getElementById(`indicator-chart-${indicator.id}`)
        if (currentContainer) {
          chart.applyOptions({ width: currentContainer.clientWidth })
        }
      }
      window.addEventListener('resize', handleIndicatorResize)
      // Store the resize handler in a data attribute so we can remove it later
      ;(chart as ChartWithResize).__resizeHandler = handleIndicatorResize

      indicatorChartsRef.current.set(indicator.id, chart)
      created = true
      })
      if (created) setPanelVersion(version => version + 1)
    })

    // Remove charts for indicators that no longer exist
    const existingOscillatorIds = new Set(oscillators.map(i => i.id))
    indicatorChartsRef.current.forEach((chart, id) => {
      if (!existingOscillatorIds.has(id)) {
        // Unsubscribe from time scale changes
        const callback = syncCallbacksRef.current.get(id)
        if (callback) {
          try {
            chart.timeScale().unsubscribeVisibleTimeRangeChange(callback)
          } catch {
            // Already unsubscribed
          }
          syncCallbacksRef.current.delete(id)
        }
        // Remove resize handler
        const resizeHandler = (chart as ChartWithResize).__resizeHandler
        if (resizeHandler) {
          window.removeEventListener('resize', resizeHandler)
        }
        try {
          chart.remove()
        } catch {
          // Chart may have already been removed
        }
        indicatorChartsRef.current.delete(id)
      }
    })

    return () => {
      cancelled = true
    }
  }, [panelsVisible, indicators, indicatorChartsRef, syncAllChartsToRange, syncCallbacksRef])

  // Cleanup indicator charts when component unmounts
  useEffect(() => {
    // Capture the (stable, mutated-in-place) maps for cleanup.
    const indicatorCharts = indicatorChartsRef.current
    const syncCallbacks = syncCallbacksRef.current
    return () => {
      indicatorCharts.forEach((chart, id) => {
        // Unsubscribe from time scale changes
        const callback = syncCallbacks.get(id)
        if (callback) {
          try {
            chart.timeScale().unsubscribeVisibleTimeRangeChange(callback)
          } catch {
            // Already unsubscribed
          }
          syncCallbacks.delete(id)
        }
        // Remove resize handler
        const resizeHandler = (chart as ChartWithResize).__resizeHandler
        if (resizeHandler) {
          window.removeEventListener('resize', resizeHandler)
        }
        try {
          chart.remove()
        } catch {
          // Chart may have already been removed
        }
      })
      indicatorCharts.clear()
    }
  }, [indicatorChartsRef, syncCallbacksRef])

  return {
    indicators,
    panelVersion,
    showIndicatorModal,
    setShowIndicatorModal,
    indicatorSearch,
    setIndicatorSearch,
    editingIndicator,
    setEditingIndicator,
    addIndicator,
    removeIndicator,
    updateIndicatorSettings,
    renderIndicators,
  }
}
