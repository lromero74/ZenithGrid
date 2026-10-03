import { useState, useEffect, useRef, useCallback } from 'react'
import { X } from 'lucide-react'
import { api } from '../../services/api'
import { getApiErrorMessage, isCanceledRequest } from '../../utils/apiError'
import { DepthChart } from '../trading/DepthChart'
import { formatPriceForQuote, getQuotePrecision, estimateNetClosePreview } from './positionUtils'

interface LimitCloseModalProps {
  positionId: number
  dealNumber?: number | null  // User-facing deal number (null for failed positions)
  productId: string
  totalAmount: number
  quoteCurrency: string
  totalQuoteSpent: number  // Cost basis for P/L calculation
  entryFeesQuote?: number  // Entry fees paid (for net P/L preview)
  isEditing?: boolean  // Whether we're editing an existing order
  currentLimitPrice?: number  // Current limit price if editing
  readOnly?: boolean
  onClose: () => void
  onSuccess: () => void
}

interface TickerData {
  best_bid: number
  best_ask: number
  mark_price: number
  last_price: number
}

interface ProductPrecision {
  quote_increment: string
  quote_decimals: number
  base_increment: string
}

export function LimitCloseModal({
  positionId,
  dealNumber,
  productId,
  totalAmount,
  quoteCurrency,
  totalQuoteSpent,
  entryFeesQuote = 0,
  isEditing = false,
  currentLimitPrice,
  readOnly = false,
  onClose,
  onSuccess
}: LimitCloseModalProps) {
  const [ticker, setTicker] = useState<TickerData | null>(null)
  const [productPrecision, setProductPrecision] = useState<ProductPrecision | null>(null)
  const [limitPrice, setLimitPrice] = useState<number>(currentLimitPrice || 0)
  const [sliderStep, setSliderStep] = useState<number>(0) // Step index (0 to numSteps)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [btcUsdPrice, setBtcUsdPrice] = useState<number>(0)
  const [showLossConfirmation, setShowLossConfirmation] = useState(false)
  const hasInitializedSlider = useRef(false)
  // Order type: GTC (Good 'til Cancelled) or GTD (Good 'til Date)
  const [timeInForce, setTimeInForce] = useState<'gtc' | 'gtd'>('gtc')
  const [endTime, setEndTime] = useState<string>('') // ISO datetime string for GTD orders
  // Order book range from DepthChart for extended slider
  const [orderBookRange, setOrderBookRange] = useState<{
    lowestBid: number
    highestAsk: number
    bestBid: number
    bestAsk: number
  } | null>(null)

  // Handle ESC key to close modal (same as Cancel button)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (showLossConfirmation) {
          setShowLossConfirmation(false)
        } else {
          onClose()
        }
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [showLossConfirmation, onClose])

  // Fetch product precision data
  useEffect(() => {
    const controller = new AbortController()
    const fetchPrecision = async () => {
      try {
        const response = await api.get(`/product-precision/${productId}`, {
          signal: controller.signal,
        })
        setProductPrecision(response.data)
      } catch (err) {
        if (isCanceledRequest(err)) return
        console.error('Failed to fetch product precision:', err)
        // Use defaults if fetch fails
        const prec = getQuotePrecision(quoteCurrency)
        setProductPrecision({
          quote_increment: Math.pow(10, -prec).toFixed(prec),
          quote_decimals: prec,
          base_increment: '0.00000001'
        })
      }
    }
    fetchPrecision()
    return () => controller.abort()
  }, [productId, quoteCurrency])

  // Fetch BTC/USD price for USD conversion (only for BTC pairs)
  useEffect(() => {
    if (quoteCurrency !== 'BTC') return

    const controller = new AbortController()
    const fetchBtcPrice = async () => {
      try {
        const response = await api.get('/market/btc-usd-price', {
          signal: controller.signal,
        })
        setBtcUsdPrice(response.data.price || 0)
      } catch (err) {
        if (isCanceledRequest(err)) return
        console.error('Failed to fetch BTC/USD price:', err)
      }
    }
    fetchBtcPrice()
    return () => controller.abort()
  }, [quoteCurrency])

  // Fetch ticker data
  useEffect(() => {
    const controller = new AbortController()
    const fetchTicker = async () => {
      try {
        const response = await api.get(`/positions/${positionId}/ticker`, {
          signal: controller.signal,
        })
        const data = response.data
        setTicker(data)
        // Price initialization is handled by separate useEffect with hasInitializedSlider
      } catch (err) {
        if (isCanceledRequest(err)) return
        setError(getApiErrorMessage(err, 'Failed to fetch ticker data'))
      }
    }

    fetchTicker()
    // Refresh ticker every 5 seconds
    const interval = setInterval(fetchTicker, 5000)
    return () => {
      controller.abort()
      clearInterval(interval)
    }
  }, [positionId])

  // Helper function to round price to correct increment (nearest)
  const roundToIncrement = (price: number): number => {
    if (!productPrecision) return price

    const increment = parseFloat(productPrecision.quote_increment)
    // Round to nearest increment
    const rounded = Math.round(price / increment) * increment

    // Return with proper decimal precision
    const decimals = productPrecision.quote_decimals
    return parseFloat(rounded.toFixed(decimals))
  }

  // Helper function to round price UP to correct increment (for mark price on sells)
  const roundUpToIncrement = useCallback((price: number): number => {
    if (!productPrecision) return price

    const increment = parseFloat(productPrecision.quote_increment)
    // Round UP to next valid increment
    const rounded = Math.ceil(price / increment) * increment

    // Return with proper decimal precision
    const decimals = productPrecision.quote_decimals
    return parseFloat(rounded.toFixed(decimals))
  }, [productPrecision])

  // Calculate slider parameters based on precision
  // Uses full order book depth range when available
  const getSliderParams = useCallback(() => {
    if (!ticker || !productPrecision) return {
      numSteps: 100,
      increment: 0,
      rangeStart: 0,
      rangeEnd: 0,
      bidPercent: 0,
      askPercent: 100,
      isExtendedRange: false
    }

    const increment = parseFloat(productPrecision.quote_increment)
    const { best_bid, best_ask } = ticker

    // Use order book range if available (full depth), otherwise fall back to bid-ask spread
    let rangeStart: number
    let rangeEnd: number
    let isExtendedRange = false

    if (orderBookRange) {
      // Use full order book depth
      rangeStart = orderBookRange.lowestBid
      rangeEnd = orderBookRange.highestAsk
      isExtendedRange = true

      // Extend further if current limit price is outside order book range
      if (limitPrice > 0 && limitPrice < rangeStart) {
        rangeStart = limitPrice
      }
      if (limitPrice > rangeEnd) {
        rangeEnd = limitPrice
      }
    } else {
      // Fall back to simple bid-ask spread
      rangeStart = best_bid
      rangeEnd = best_ask

      // Extend if limit price is outside
      if (limitPrice > 0 && limitPrice < rangeStart) {
        rangeStart = limitPrice
      }
      if (limitPrice > rangeEnd) {
        rangeEnd = limitPrice
      }
    }

    const range = rangeEnd - rangeStart
    const numSteps = Math.round(range / increment)

    // Calculate where best bid and ask fall on the slider (as percentages)
    const bidPercent = range > 0 ? ((best_bid - rangeStart) / range) * 100 : 0
    const askPercent = range > 0 ? ((best_ask - rangeStart) / range) * 100 : 100

    return {
      numSteps: Math.max(1, numSteps),
      increment,
      rangeStart,
      rangeEnd,
      bidPercent,
      askPercent,
      isExtendedRange
    }
  }, [limitPrice, orderBookRange, productPrecision, ticker])

  // Initialize price ONCE when ticker/precision first loads
  // When editing: use the current limit price from the existing order
  // When creating new: default to mark price
  useEffect(() => {
    if (!ticker || !productPrecision) return
    if (hasInitializedSlider.current) return  // Only initialize once

    if (isEditing && currentLimitPrice) {
      // Keep the existing limit price when editing
      setLimitPrice(currentLimitPrice)
    } else {
      // Start at mark price (middle of bid/ask), rounded UP to valid precision
      const initialPrice = roundUpToIncrement(ticker.mark_price)
      setLimitPrice(initialPrice)
    }
    hasInitializedSlider.current = true
  }, [ticker, productPrecision, isEditing, currentLimitPrice, roundUpToIncrement])

  // Update slider step to match current price (for visual display)
  // This runs on ticker updates to keep slider position accurate
  useEffect(() => {
    if (!ticker || !productPrecision || limitPrice === 0) return

    const { numSteps, rangeStart, increment } = getSliderParams()

    // Calculate step from current price relative to rangeStart
    const step = Math.round((limitPrice - rangeStart) / increment)
    // Clamp to valid range
    setSliderStep(Math.max(0, Math.min(numSteps, step)))
  }, [ticker, productPrecision, limitPrice, getSliderParams])

  // Handle slider change - update price from new step
  const handleSliderChange = (newStep: number) => {
    if (!ticker || !productPrecision) return

    setShowLossConfirmation(false)

    const { rangeStart, increment } = getSliderParams()
    const decimals = productPrecision.quote_decimals

    const rawPrice = rangeStart + (newStep * increment)
    const roundedPrice = parseFloat(rawPrice.toFixed(decimals))
    setLimitPrice(roundedPrice)
  }

  // Net profit/loss preview at the limit price, mirroring the backend
  // calculate_profit authority (entry fees + estimated exit fee).
  const netPreview = () =>
    estimateNetClosePreview({
      limitPrice,
      baseAmount: totalAmount,
      quoteSpent: totalQuoteSpent,
      entryFeesQuote,
    })

  // Calculate profit/loss at current limit price
  const calculateProfitLoss = () => {
    const { netProfit, netProfitPct } = netPreview()
    const profitLossBtc = netProfit
    const profitLossUsd = quoteCurrency === 'BTC' ? profitLossBtc * btcUsdPrice : profitLossBtc
    const profitLossPercent = netProfitPct
    const isLoss = profitLossBtc < 0
    return { profitLossBtc, profitLossUsd, profitLossPercent, isLoss }
  }

  const handleSubmitClick = () => {
    const { isLoss } = calculateProfitLoss()
    if (isLoss && !showLossConfirmation) {
      // Show loss confirmation first
      setShowLossConfirmation(true)
      return
    }
    // Proceed with actual submission
    handleSubmit()
  }

  const handleSubmit = async () => {
    setIsSubmitting(true)
    setError(null)

    // Validate GTD orders have end_time
    if (timeInForce === 'gtd' && !endTime) {
      setError('Please select an expiration date for Good \'til Date orders')
      setIsSubmitting(false)
      return
    }

    try {
      // Convert local datetime to ISO 8601 UTC format for API
      // endTime is stored as YYYY-MM-DDTHH:MM (local time from datetime-local input)
      const endTimeIso = timeInForce === 'gtd' && endTime
        ? new Date(endTime).toISOString()  // Converts local time to UTC
        : null

      if (isEditing) {
        // Update existing limit order
        await api.post(`/positions/${positionId}/update-limit-close`, {
          new_limit_price: limitPrice,
          time_in_force: timeInForce,
          end_time: endTimeIso
        })
      } else {
        // Create new limit order
        await api.post(`/positions/${positionId}/limit-close`, {
          limit_price: limitPrice,
          time_in_force: timeInForce,
          end_time: endTimeIso
        })
      }
      onSuccess()
      onClose()
    } catch (err) {
      setError(getApiErrorMessage(err, `Failed to ${isEditing ? 'update' : 'place'} limit order`))
    } finally {
      setIsSubmitting(false)
      setShowLossConfirmation(false)
    }
  }

  const handlePriceInput = (value: string) => {
    const price = parseFloat(value)
    if (isNaN(price) || !ticker || !productPrecision) return

    // Reset loss confirmation when price changes
    setShowLossConfirmation(false)

    // Round to correct increment before setting
    const roundedPrice = roundToIncrement(price)
    setLimitPrice(roundedPrice)

    // Slider step will be recalculated in the useEffect based on new price
  }

  // Get step size for price input (use product precision quote_increment)
  const getStepSize = () => {
    if (productPrecision) {
      return parseFloat(productPrecision.quote_increment)
    }
    // Fallback default derived from the quote currency's display precision
    return Math.pow(10, -getQuotePrecision(quoteCurrency))
  }

  const formatPrice = (price: number) => formatPriceForQuote(price, quoteCurrency)

  const estimatedProceeds = limitPrice * totalAmount

  // Net breakeven for the depth chart: price where fee-adjusted P/L is
  // zero (proceeds net of exit fee cover spent + entry fees).
  const breakevenPrice = (() => {
    const { feeRate, costBasis } = netPreview()
    return totalAmount > 0 && feeRate < 1 ? costBasis / totalAmount / (1 - feeRate) : 0
  })()

  return (
    <div className="fixed inset-0 bg-black/50 flex justify-center z-50 p-2 sm:p-4 overflow-y-auto">
      <div className="bg-slate-800 rounded-lg w-full max-w-2xl max-h-[95vh] flex flex-col my-auto mx-1 sm:mx-auto">
        {/* Main Content */}
        <div className="flex flex-1 min-h-0">
        <div className="flex-1 min-w-0 flex flex-col">
          {/* Header */}
          <div className="p-4 sm:p-6 border-b border-slate-700 flex items-start justify-between gap-3 shrink-0">
            <h2 className="text-lg sm:text-xl font-bold text-white min-w-0">
              <span className="block sm:inline">
                {isEditing ? 'Update Limit Order' : 'Close Position at Limit Price'}
              </span>
              <span className="block sm:inline text-sm sm:text-base font-normal text-slate-400 sm:ml-3">
                {dealNumber ? `Deal #${dealNumber}` : `Position #${positionId}`} · {productId}
              </span>
            </h2>
            <button
              onClick={onClose}
              className="text-slate-400 hover:text-white transition-colors"
            >
              <X size={24} />
            </button>
          </div>

          {/* Body */}
          <div className="p-4 sm:p-6 space-y-6 overflow-y-auto flex-1 min-h-0">
            {error && (
              <div className="bg-red-500/10 border border-red-500 rounded p-4 text-red-400 text-sm">
                {error}
              </div>
            )}

            {/* Ticker Info */}
            {ticker && (
              <div className="bg-slate-900 rounded-lg p-4 space-y-2">
                <div className="flex justify-between text-sm">
                  <span className="text-slate-400">Best Bid:</span>
                <span className="text-green-400 font-mono">{formatPrice(ticker.best_bid)} {quoteCurrency}</span>
              </div>
              <div className="flex justify-between text-sm">
                <span className="text-slate-400">Mark Price:</span>
                <span className="text-blue-400 font-mono">{formatPrice(roundUpToIncrement(ticker.mark_price))} {quoteCurrency}</span>
              </div>
              <div className="flex justify-between text-sm">
                <span className="text-slate-400">Best Ask:</span>
                <span className="text-red-400 font-mono">{formatPrice(ticker.best_ask)} {quoteCurrency}</span>
              </div>
            </div>
          )}

          {/* Slider */}
          {ticker && productPrecision && (() => {
            const { isLoss } = calculateProfitLoss()
            const sliderColor = isLoss ? '#ef4444' : '#22c55e'  // Red when at loss, green when profit
            const { numSteps, rangeStart, rangeEnd, bidPercent, askPercent, isExtendedRange } = getSliderParams()

            // Calculate slider position as percentage for visual display
            const sliderPercent = numSteps > 0 ? (sliderStep / numSteps) * 100 : 50

            // Breakeven tick uses the outer net breakeven (fee-adjusted).
            const range = rangeEnd - rangeStart
            const breakevenPercent = range > 0 ? ((breakevenPrice - rangeStart) / range) * 100 : -1
            const showBreakevenTick = breakevenPercent >= 0 && breakevenPercent <= 100

            // Calculate tick marks - show max ~40 ticks for readability
            const maxTicks = 40
            const tickInterval = numSteps <= maxTicks ? 1 : Math.ceil(numSteps / maxTicks)
            const ticks: number[] = []
            for (let i = 0; i <= numSteps; i += tickInterval) {
              ticks.push(i)
            }
            // Always include the last tick
            if (ticks[ticks.length - 1] !== numSteps) {
              ticks.push(numSteps)
            }

            return (
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <label className="block text-sm font-medium text-slate-300">
                    Select Limit Price {isLoss && <span className="text-red-400 text-xs ml-2">(below breakeven)</span>}
                  </label>
                  {/* Quick-select buttons */}
                  <div className="flex gap-1">
                    <button
                      type="button"
                      onClick={() => {
                        setLimitPrice(roundToIncrement(ticker.best_bid))
                        setShowLossConfirmation(false)
                      }}
                      className="px-2 py-0.5 text-xs bg-green-600/30 hover:bg-green-600/50 text-green-400 rounded border border-green-600/50 transition-colors"
                      title={`Best Bid: ${formatPrice(ticker.best_bid)}`}
                    >
                      Bid
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setLimitPrice(roundUpToIncrement(ticker.mark_price))
                        setShowLossConfirmation(false)
                      }}
                      className="px-2 py-0.5 text-xs bg-blue-600/30 hover:bg-blue-600/50 text-blue-400 rounded border border-blue-600/50 transition-colors"
                      title={`Mark Price: ${formatPrice(roundUpToIncrement(ticker.mark_price))}`}
                    >
                      Mark
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setLimitPrice(roundToIncrement(ticker.best_ask))
                        setShowLossConfirmation(false)
                      }}
                      className="px-2 py-0.5 text-xs bg-red-600/30 hover:bg-red-600/50 text-red-400 rounded border border-red-600/50 transition-colors"
                      title={`Best Ask: ${formatPrice(ticker.best_ask)}`}
                    >
                      Ask
                    </button>
                  </div>
                </div>
                <div className="relative">
                  {/* Tick marks container - positioned behind slider */}
                  <div className="absolute inset-0 flex items-center pointer-events-none" style={{ height: '8px' }}>
                    <div className="relative w-full h-full">
                      {ticks.map((tick) => {
                        const tickPercent = numSteps > 0 ? (tick / numSteps) * 100 : 0
                        const isInFilledRegion = tickPercent <= sliderPercent
                        return (
                          <div
                            key={tick}
                            className="absolute top-0 h-full"
                            style={{
                              left: `${tickPercent}%`,
                              width: '1px',
                              backgroundColor: isInFilledRegion
                                ? (isLoss ? 'rgba(185, 28, 28, 0.6)' : 'rgba(21, 128, 61, 0.6)')  // Darker shade of slider color
                                : 'rgba(100, 116, 139, 0.5)',  // slate-500 with opacity
                              transform: 'translateX(-50%)'
                            }}
                          />
                        )
                      })}
                    </div>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max={numSteps}
                    step="1"
                    value={sliderStep}
                    onChange={(e) => handleSliderChange(parseInt(e.target.value))}
                    className="w-full h-2 bg-transparent rounded-lg appearance-none cursor-pointer relative z-10"
                    style={{
                      background: `linear-gradient(to right, ${sliderColor} ${sliderPercent}%, #475569 ${sliderPercent}%)`
                    }}
                  />
                  {/* Best Bid marker - show when using extended order book range */}
                  {isExtendedRange && (
                    <div
                      className="absolute top-0 w-0.5 h-4 bg-green-400 -translate-x-1/2 pointer-events-none z-20"
                      style={{ left: `${bidPercent}%`, marginTop: '-3px' }}
                      title={`Best Bid: ${formatPrice(ticker.best_bid)}`}
                    >
                      <div className="absolute -top-4 left-1/2 -translate-x-1/2 text-[10px] text-green-400 whitespace-nowrap">
                        Bid
                      </div>
                    </div>
                  )}
                  {/* Best Ask marker - show when using extended order book range */}
                  {isExtendedRange && (
                    <div
                      className="absolute top-0 w-0.5 h-4 bg-red-400 -translate-x-1/2 pointer-events-none z-20"
                      style={{ left: `${askPercent}%`, marginTop: '-3px' }}
                      title={`Best Ask: ${formatPrice(ticker.best_ask)}`}
                    >
                      <div className="absolute -top-4 left-1/2 -translate-x-1/2 text-[10px] text-red-400 whitespace-nowrap">
                        Ask
                      </div>
                    </div>
                  )}
                  {/* Breakeven tick mark */}
                  {showBreakevenTick && (
                    <div
                      className="absolute top-0 w-0.5 h-4 bg-yellow-400 -translate-x-1/2 pointer-events-none z-20"
                      style={{ left: `${breakevenPercent}%`, marginTop: '-3px' }}
                      title={`Breakeven: ${formatPrice(breakevenPrice)}`}
                    >
                      <div className="absolute -top-4 left-1/2 -translate-x-1/2 text-[10px] text-yellow-400 whitespace-nowrap">
                        BE
                      </div>
                    </div>
                  )}
                  {/* Range labels - show Low/High when using full order book */}
                  <div className="flex justify-between text-xs text-slate-400 mt-1">
                    {isExtendedRange ? (
                      <span className="text-slate-500">Low</span>
                    ) : (
                      <span>Bid</span>
                    )}
                    <span>Mark</span>
                    {isExtendedRange ? (
                      <span className="text-slate-500">High</span>
                    ) : (
                      <span>Ask</span>
                    )}
                  </div>
                </div>
              </div>
            )
          })()}

          {/* Manual Price Input */}
          {(() => {
            const { isLoss } = calculateProfitLoss()
            return (
              <div className="space-y-2">
                <label className="block text-sm font-medium text-slate-300">
                  Limit Price ({quoteCurrency})
                </label>
                <input
                  type="number"
                  value={limitPrice}
                  onChange={(e) => handlePriceInput(e.target.value)}
                  step={getStepSize()}
                  className={`w-full px-4 py-2 bg-slate-900 border rounded-lg text-white font-mono focus:outline-none focus:ring-2 ${
                    isLoss
                      ? 'border-red-500 focus:ring-red-500'
                      : 'border-slate-700 focus:ring-blue-500'
                  }`}
                />
              </div>
            )
          })()}

          {/* Order Type Selector */}
          <div className="space-y-3">
            <label className="block text-sm font-medium text-slate-300">
              Order Type
            </label>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => {
                  setTimeInForce('gtc')
                  setEndTime('')
                }}
                className={`flex-1 px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
                  timeInForce === 'gtc'
                    ? 'bg-blue-600 text-white'
                    : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                }`}
              >
                Good 'til Cancelled
              </button>
              <button
                type="button"
                onClick={() => setTimeInForce('gtd')}
                className={`flex-1 px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
                  timeInForce === 'gtd'
                    ? 'bg-blue-600 text-white'
                    : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                }`}
              >
                Good 'til Date
              </button>
            </div>

            {/* Date/Time picker for GTD orders */}
            {timeInForce === 'gtd' && (
              <div className="space-y-2">
                <label className="block text-sm text-slate-400">
                  Expires at (your local time):
                </label>
                <input
                  type="datetime-local"
                  value={endTime}
                  onChange={(e) => {
                    // Store as local datetime-local format (YYYY-MM-DDTHH:MM)
                    // Will convert to ISO 8601 UTC when submitting
                    setEndTime(e.target.value)
                  }}
                  min={(() => {
                    // Get current local time as datetime-local format
                    const now = new Date()
                    const year = now.getFullYear()
                    const month = String(now.getMonth() + 1).padStart(2, '0')
                    const day = String(now.getDate()).padStart(2, '0')
                    const hours = String(now.getHours()).padStart(2, '0')
                    const minutes = String(now.getMinutes()).padStart(2, '0')
                    return `${year}-${month}-${day}T${hours}:${minutes}`
                  })()}
                  className="w-full px-4 py-2 bg-slate-900 border border-slate-700 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                {!endTime && (
                  <p className="text-xs text-yellow-400">Please select an expiration date</p>
                )}
              </div>
            )}
          </div>

          {/* Order Details */}
          {(() => {
            const { profitLossBtc, profitLossUsd, profitLossPercent, isLoss } = calculateProfitLoss()
            return (
              <div className="bg-slate-900 rounded-lg p-4 space-y-2">
                <div className="flex justify-between text-sm">
                  <span className="text-slate-400">Order Type:</span>
                  <span className="text-white">
                    Limit ({timeInForce === 'gtc' ? 'Good-Til-Cancelled' : 'Good-Til-Date'})
                  </span>
                </div>
                {timeInForce === 'gtd' && endTime && (
                  <div className="flex justify-between text-sm">
                    <span className="text-slate-400">Expires:</span>
                    <span className="text-yellow-400">
                      {new Date(endTime).toLocaleString(undefined, {
                        month: 'short',
                        day: 'numeric',
                        year: 'numeric',
                        hour: 'numeric',
                        minute: '2-digit',
                        hour12: true
                      })}
                    </span>
                  </div>
                )}
                <div className="flex justify-between text-sm">
                  <span className="text-slate-400">Amount to Sell:</span>
                  <span className="text-white font-mono">{totalAmount.toFixed(8)}</span>
                </div>
                <div className="flex justify-between text-sm">
                  <span className="text-slate-400">Estimated Proceeds:</span>
                  <span className={`font-mono ${isLoss ? 'text-red-400' : 'text-green-400'}`}>
                    {formatPrice(estimatedProceeds)} {quoteCurrency}
                  </span>
                </div>
                <div className="flex justify-between text-sm">
                  <span className="text-slate-400">Est. P/L:</span>
                  <span className={`font-mono ${isLoss ? 'text-red-400' : 'text-green-400'}`}>
                    {isLoss ? '' : '+'}{quoteCurrency === 'BTC' ? profitLossBtc.toFixed(8) : profitLossBtc.toFixed(2)} {quoteCurrency}
                    {quoteCurrency === 'BTC' && btcUsdPrice > 0 && (
                      <span className="ml-2 text-slate-400">
                        (${isLoss ? '-' : '+'}${Math.abs(profitLossUsd).toFixed(2)})
                      </span>
                    )}
                    <span className="ml-2">({profitLossPercent >= 0 ? '+' : ''}{profitLossPercent.toFixed(2)}%)</span>
                  </span>
                </div>
              </div>
            )
          })()}

          {/* Loss Warning (shown when selling at a loss and confirmed) */}
          {showLossConfirmation && (() => {
            const { profitLossBtc, profitLossUsd, profitLossPercent } = calculateProfitLoss()
            return (
              <div className="bg-red-500/20 border-2 border-red-500 rounded p-4 text-red-300 text-sm space-y-2">
                <div className="flex items-center gap-2 font-bold text-red-400">
                  <span className="text-xl">⚠️</span>
                  <span>This order will result in a LOSS</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-sm">
                  <div>
                    <span className="text-slate-400">Loss ({quoteCurrency}):</span>
                    <span className="ml-2 font-mono text-red-400">
                      {quoteCurrency === 'BTC' ? profitLossBtc.toFixed(8) : profitLossBtc.toFixed(2)} {quoteCurrency}
                    </span>
                  </div>
                  {quoteCurrency === 'BTC' && btcUsdPrice > 0 && (
                    <div>
                      <span className="text-slate-400">Loss (USD):</span>
                      <span className="ml-2 font-mono text-red-400">${Math.abs(profitLossUsd).toFixed(2)}</span>
                    </div>
                  )}
                  <div>
                    <span className="text-slate-400">Loss %:</span>
                    <span className="ml-2 font-mono text-red-400">{profitLossPercent.toFixed(2)}%</span>
                  </div>
                </div>
                <p className="mt-2 text-yellow-400 font-semibold">Are you sure you want to sell at a loss?</p>
              </div>
            )
          })()}

          {/* Standard Warning (shown when not confirming loss) */}
          {!showLossConfirmation && (
            <div className="bg-yellow-500/10 border border-yellow-500 rounded p-4 text-yellow-400 text-sm">
              <strong>Note:</strong> Your limit order may fill partially or not at all if the market price doesn't reach your limit price. You can edit or cancel the order from the positions page.
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="p-4 sm:p-6 border-t border-slate-700 flex gap-3 shrink-0">
          <button
            onClick={() => {
              if (showLossConfirmation) {
                setShowLossConfirmation(false)
              } else {
                onClose()
              }
            }}
            className="flex-1 px-4 py-2 bg-slate-700 hover:bg-slate-600 rounded-lg transition-colors"
            disabled={isSubmitting}
          >
            {showLossConfirmation ? 'Go Back' : 'Cancel'}
          </button>
          <button
            onClick={handleSubmitClick}
            className={`flex-1 px-4 py-2 rounded-lg font-semibold transition-colors ${
              readOnly
                ? 'bg-slate-600 cursor-not-allowed opacity-50'
                : showLossConfirmation
                  ? 'bg-red-600 hover:bg-red-700'
                  : 'bg-blue-600 hover:bg-blue-700'
            }`}
            disabled={isSubmitting || !ticker || readOnly}
            title={readOnly ? 'View only — shadow members cannot place orders' : undefined}
          >
            {readOnly
              ? 'View Only'
              : isSubmitting
                ? (isEditing ? 'Updating...' : 'Placing Order...')
                : showLossConfirmation
                  ? 'Yes, Sell at Loss'
                  : (isEditing ? 'Update Limit Order' : 'Place Limit Order')
            }
          </button>
        </div>
        </div>
        </div>

        {/* Depth Chart - Right Side (hidden on narrow viewports where it would
            squeeze the price input; shown from sm up) */}
        <div className="hidden sm:block w-32 shrink-0 border-l border-slate-700 p-2">
          <DepthChart
            productId={productId}
            limitPrice={limitPrice}
            breakevenPrice={breakevenPrice}
            quoteCurrency={quoteCurrency}
            onPriceClick={(price) => {
              // Round to correct increment and set as limit price
              const roundedPrice = roundToIncrement(price)
              setLimitPrice(roundedPrice)
              setShowLossConfirmation(false)
            }}
            onOrderBookUpdate={(lowestBid, highestAsk, bestBid, bestAsk) => {
              setOrderBookRange({ lowestBid, highestAsk, bestBid, bestAsk })
            }}
          />
        </div>
      </div>
    </div>
  )
}
