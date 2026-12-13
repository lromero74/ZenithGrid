// Technical indicator calculation functions
import type { CandleData, MACDResult, BollingerBandsResult, StochasticResult } from './types'

/**
 * Calculate Simple Moving Average (SMA)
 * @param data Array of price values
 * @param period Number of periods for the moving average
 * @returns Array of SMA values (null for insufficient data points)
 */
export function calculateSMA(data: number[], period: number): (number | null)[] {
  const result: (number | null)[] = []
  // Use running sum O(N) instead of slice+reduce O(N*P)
  let windowSum = 0
  for (let i = 0; i < data.length; i++) {
    windowSum += data[i]
    if (i < period - 1) {
      result.push(null)
    } else {
      if (i >= period) {
        windowSum -= data[i - period]
      }
      result.push(windowSum / period)
    }
  }
  return result
}

/**
 * Calculate Exponential Moving Average (EMA)
 * @param data Array of price values
 * @param period Number of periods for the moving average
 * @returns Array of EMA values (null for insufficient data points)
 */
export function calculateEMA(data: number[], period: number): (number | null)[] {
  const result: (number | null)[] = []
  const multiplier = 2 / (period + 1)

  if (data.length < period) return data.map(() => null)

  const initialSMA = data.slice(0, period).reduce((a, b) => a + b, 0) / period
  for (let i = 0; i < period - 1; i++) {
    result.push(null)
  }

  let ema = initialSMA
  result[period - 1] = ema

  for (let i = period; i < data.length; i++) {
    ema = (data[i] - ema) * multiplier + ema
    result.push(ema)
  }

  return result
}

function isValidPeriod(period: number): boolean {
  return Number.isSafeInteger(period) && period > 0
}

/**
 * Calculate Relative Strength Index (RSI)
 * @param data Array of price values
 * @param period Number of periods (default: 14)
 * @returns Array of RSI values (null for insufficient data points)
 */
export function calculateRSI(data: number[], period: number = 14): (number | null)[] {
  const result = Array<number | null>(data.length).fill(null)
  if (!isValidPeriod(period) || data.length <= period) return result

  // Match IndicatorCalculator.calculate_rsi on every prefix, including the latest close.
  let gain = 0
  let loss = 0
  for (let i = 1; i < data.length; i++) {
    const delta = data[i] - data[i - 1]
    if (i <= period) {
      gain += Math.max(delta, 0)
      loss += Math.max(-delta, 0)
      if (i < period) continue
      gain /= period
      loss /= period
    } else {
      gain = (gain * (period - 1) + Math.max(delta, 0)) / period
      loss = (loss * (period - 1) + Math.max(-delta, 0)) / period
    }
    result[i] = loss === 0 ? 100 : 100 - 100 / (1 + gain / loss)
  }
  return result
}

/**
 * Calculate MACD (Moving Average Convergence Divergence)
 * @param data Array of price values
 * @param fastPeriod Fast EMA period (default: 12)
 * @param slowPeriod Slow EMA period (default: 26)
 * @param signalPeriod Signal line period (default: 9)
 * @returns Object containing MACD line, signal line, and histogram
 */
export function calculateMACD(
  data: number[],
  fastPeriod: number = 12,
  slowPeriod: number = 26,
  signalPeriod: number = 9
): MACDResult {
  const fastEMA = calculateEMA(data, fastPeriod)
  const slowEMA = calculateEMA(data, slowPeriod)

  const macdLine: (number | null)[] = []
  for (let i = 0; i < data.length; i++) {
    if (fastEMA[i] !== null && slowEMA[i] !== null) {
      macdLine.push(fastEMA[i]! - slowEMA[i]!)
    } else {
      macdLine.push(null)
    }
  }

  const macdValues = macdLine.filter(v => v !== null) as number[]
  const signalEMA = calculateEMA(macdValues, signalPeriod)

  const signalLine: (number | null)[] = []
  let signalIndex = 0
  for (let i = 0; i < macdLine.length; i++) {
    if (macdLine[i] !== null) {
      signalLine.push(signalEMA[signalIndex] ?? null)
      signalIndex++
    } else {
      signalLine.push(null)
    }
  }

  const histogram: (number | null)[] = []
  for (let i = 0; i < macdLine.length; i++) {
    if (macdLine[i] !== null && signalLine[i] !== null) {
      histogram.push(macdLine[i]! - signalLine[i]!)
    } else {
      histogram.push(null)
    }
  }

  return { macd: macdLine, signal: signalLine, histogram }
}

/**
 * Calculate Bollinger Bands
 * @param data Array of price values
 * @param period Number of periods (default: 20)
 * @param stdDev Number of standard deviations (default: 2)
 * @returns Object containing upper, middle, and lower bands
 */
export function calculateBollingerBands(
  data: number[],
  period: number = 20,
  stdDev: number = 2
): BollingerBandsResult {
  const middle = calculateSMA(data, period)
  const upper: (number | null)[] = []
  const lower: (number | null)[] = []

  // Compute variance using running sum of squares O(N) instead of slice per element O(N*P)
  let sumSq = 0
  for (let i = 0; i < data.length; i++) {
    sumSq += data[i] * data[i]
    if (i >= period) {
      sumSq -= data[i - period] * data[i - period]
    }
    if (i < period - 1 || middle[i] === null) {
      upper.push(null)
      lower.push(null)
    } else {
      const mean = middle[i]!
      // variance = E[x^2] - (E[x])^2
      const variance = Math.max(0, sumSq / period - mean * mean)
      const std = Math.sqrt(variance)
      upper.push(mean + stdDev * std)
      lower.push(mean - stdDev * std)
    }
  }

  return { upper, middle, lower }
}

/**
 * Calculate Stochastic Oscillator
 * @param highs Array of high prices
 * @param lows Array of low prices
 * @param closes Array of close prices
 * @param kPeriod %K period (default: 14)
 * @param dPeriod %D period (default: 3)
 * @returns Object containing %K and %D lines
 */
export function calculateStochastic(
  highs: number[],
  lows: number[],
  closes: number[],
  kPeriod: number = 14,
  dPeriod: number = 3
): StochasticResult {
  const dLine = Array<number | null>(closes.length).fill(null)
  if (!isValidPeriod(kPeriod) || kPeriod > closes.length) {
    return { k: dLine.slice(), d: dLine }
  }
  const kLine: (number | null)[] = []

  // Use monotonic deques for O(N) sliding window max/min
  // instead of slice+Math.max/min O(N*P)
  const highDeque: number[] = []  // indices of decreasing highs
  const lowDeque: number[] = []   // indices of increasing lows

  for (let i = 0; i < closes.length; i++) {
    // Maintain decreasing deque for highs
    while (highDeque.length > 0 && highs[highDeque[highDeque.length - 1]] <= highs[i]) {
      highDeque.pop()
    }
    highDeque.push(i)
    // Remove elements outside the window
    while (highDeque[0] <= i - kPeriod) {
      highDeque.shift()
    }

    // Maintain increasing deque for lows
    while (lowDeque.length > 0 && lows[lowDeque[lowDeque.length - 1]] >= lows[i]) {
      lowDeque.pop()
    }
    lowDeque.push(i)
    while (lowDeque[0] <= i - kPeriod) {
      lowDeque.shift()
    }

    if (i < kPeriod - 1) {
      kLine.push(null)
    } else {
      const highestHigh = highs[highDeque[0]]
      const lowestLow = lows[lowDeque[0]]
      const currentClose = closes[i]

      if (highestHigh === lowestLow) {
        kLine.push(50)
      } else {
        const k = ((currentClose - lowestLow) / (highestHigh - lowestLow)) * 100
        kLine.push(k)
      }
    }
  }

  // SMA already includes its own warmup. Offset only for missing K samples.
  if (isValidPeriod(dPeriod) && dPeriod <= closes.length - kPeriod + 1) {
    const offset = kPeriod - 1
    const averages = calculateSMA(kLine.slice(offset) as number[], dPeriod)
    for (let i = 0; i < averages.length; i++) dLine[offset + i] = averages[i]
  }

  return { k: kLine, d: dLine }
}

/**
 * Wilder Average True Range. Same formula as the backend safety-order ATR.
 * First ATR is the SMA of the first `period` true ranges (needs period+1 candles).
 */
export function calculateATR(
  highs: number[],
  lows: number[],
  closes: number[],
  period: number = 14
): (number | null)[] {
  const n = Math.min(highs.length, lows.length, closes.length)
  const result: (number | null)[] = Array(n).fill(null)
  if (period <= 0 || n === 0) return result

  const trueRanges: number[] = []
  for (let i = 1; i < n; i++) {
    const high = highs[i]
    const low = lows[i]
    const prevClose = closes[i - 1]
    trueRanges.push(Math.max(high - low, Math.abs(high - prevClose), Math.abs(low - prevClose)))
  }

  if (trueRanges.length < period) return result

  let atr = 0
  for (let i = 0; i < period; i++) {
    atr += trueRanges[i]
  }
  atr /= period
  result[period] = atr

  for (let i = period; i < trueRanges.length; i++) {
    atr = (atr * (period - 1) + trueRanges[i]) / period
    result[i + 1] = atr
  }

  return result
}

/**
 * Calculate Heikin-Ashi candles from regular candles
 * @param candles Array of regular candlestick data
 * @returns Array of Heikin-Ashi candlestick data
 */
export function calculateHeikinAshi(candles: CandleData[]): CandleData[] {
  if (candles.length === 0) return []

  const haCandles: CandleData[] = []
  let prevHAOpen = candles[0].open
  let prevHAClose = candles[0].close

  candles.forEach((candle, i) => {
    // HA Close = (Open + High + Low + Close) / 4
    const haClose = (candle.open + candle.high + candle.low + candle.close) / 4

    // HA Open = (Previous HA Open + Previous HA Close) / 2
    const haOpen = i === 0 ? (candle.open + candle.close) / 2 : (prevHAOpen + prevHAClose) / 2

    // HA High = Max(High, HA Open, HA Close)
    const haHigh = Math.max(candle.high, haOpen, haClose)

    // HA Low = Min(Low, HA Open, HA Close)
    const haLow = Math.min(candle.low, haOpen, haClose)

    haCandles.push({
      time: candle.time,
      open: haOpen,
      high: haHigh,
      low: haLow,
      close: haClose,
      volume: candle.volume
    })

    prevHAOpen = haOpen
    prevHAClose = haClose
  })

  return haCandles
}
