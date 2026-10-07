import type { Position } from '../../types'
import { authFetch } from '../../services/api'
import { estimateNetClosePreview } from '../../components/positions/positionUtils'

/**
 * Shape of the per-position P&L snapshot cached on positions as `_cachedPnL`.
 * Produced by `calculateUnrealizedPnL`; consumed by UI, filters, and stats.
 */
export interface CachedPnL {
  quote: number
  quoteCurrency: string
  percent: number
  usd: number
  currentPrice: number
}

export type PositionWithPnL = Position & { _cachedPnL?: CachedPnL | null }

/**
 * Calculate unrealized P&L for an open position.
 *
 * Delegates to `estimateNetClosePreview`, the single TS mirror of the backend
 * authority `calculate_profit` (backend/app/services/pnl_service.py), so the
 * figure shown here is the same NET (fee-adjusted) number the backend reports
 * for the same position — no more parallel gross copy. The backend does not
 * ship an unrealized P&L field on the spot `PositionResponse`
 * (backend/app/schemas/position.py has no `unrealized_pnl`; only the perps
 * router sets one), so this local computation is the live/loading source for
 * spot and must equal the backend's own definition. Pinned by
 * src/components/positions/unrealizedPnLParity.test.ts.
 */
export const calculateUnrealizedPnL = (
  position: Position,
  currentPrice?: number,
  btcUsdPrice?: number,
): CachedPnL | null => {
  if (position.status !== 'open') return null

  // Use real-time price if available, otherwise fall back to average buy price
  const price = currentPrice || position.average_buy_price
  const { netProfit, netProfitPct } = estimateNetClosePreview({
    limitPrice: price,
    baseAmount: position.total_base_acquired,
    quoteSpent: position.total_quote_spent,
    entryFeesQuote: position.entry_fees_quote,
  })

  const quoteCurrency = position.product_id?.split('-')[1] || 'BTC'
  let usd: number
  if (quoteCurrency === 'USD' || quoteCurrency === 'USDC' || quoteCurrency === 'USDT') {
    usd = netProfit
  } else if (quoteCurrency === 'BTC') {
    usd = netProfit * (btcUsdPrice || position.btc_usd_price_at_open || 0)
  } else {
    usd = 0 // Other quotes (ETH, etc.) — no conversion yet
  }

  return {
    quote: netProfit,
    quoteCurrency,
    // Zero cost basis is already guarded inside the shared helper (never Infinity/NaN).
    percent: netProfitPct,
    usd,
    currentPrice: price
  }
}

/**
 * Calculate overall statistics for all open positions
 */
export const calculateOverallStats = (openPositions: PositionWithPnL[]) => {
  // Calculate reserved (locked) funds and total budget by quote currency
  const reservedByQuote: Record<string, number> = {}
  const totalBudgetByQuote: Record<string, number> = {}

  openPositions.forEach(pos => {
    // Extract quote currency from product_id (e.g., "ETH-BTC" -> "BTC", "BTC-USD" -> "USD")
    const quoteCurrency = pos.product_id?.split('-')[1] || 'BTC'
    if (!reservedByQuote[quoteCurrency]) {
      reservedByQuote[quoteCurrency] = 0
    }
    if (!totalBudgetByQuote[quoteCurrency]) {
      totalBudgetByQuote[quoteCurrency] = 0
    }
    reservedByQuote[quoteCurrency] += pos.total_quote_spent
    totalBudgetByQuote[quoteCurrency] += pos.max_quote_allowed || 0
  })

  const uPnLByQuote: Record<string, number> = {}
  let totalUPnLUSD = 0
  openPositions.forEach(pos => {
    const pnl = pos._cachedPnL
    if (pnl) {
      const qc = pnl.quoteCurrency || 'BTC'
      uPnLByQuote[qc] = (uPnLByQuote[qc] || 0) + (pnl.quote || 0)
      totalUPnLUSD += (pnl.usd || 0)
    }
  })

  return {
    activeTrades: openPositions.length,
    reservedByQuote, // Reserved funds broken down by quote currency
    totalBudgetByQuote, // Total assigned budget (max_quote_allowed) by quote currency
    uPnLByQuote,
    uPnLUSD: totalUPnLUSD
  }
}

/**
 * Shape returned by `/api/positions/{id}/slippage-check`.
 * Note: `show_warning` gates the modal; other fields are displayed inside it.
 */
export interface SlippageCheckResult {
  show_warning: boolean
  product_id: string
  best_bid: number
  mark_price: number
  expected_profit_at_mark: number
  actual_profit_at_bid: number
  slippage_amount: number
  slippage_percentage: number
}

/**
 * Check slippage before market close and show warning if needed
 */
export const checkSlippageBeforeMarketClose = async (
  positionId: number,
  onShowWarning: (slippage: SlippageCheckResult, positionId: number) => void,
  onProceedDirectly: (positionId: number) => void
) => {
  try {
    const response = await authFetch(`/api/positions/${positionId}/slippage-check`)
    const slippage: SlippageCheckResult = await response.json()

    if (slippage.show_warning) {
      // Show slippage warning modal
      onShowWarning(slippage, positionId)
    } else {
      // No significant slippage, proceed directly to close confirmation
      onProceedDirectly(positionId)
    }
  } catch (err: unknown) {
    console.error('Error checking slippage:', err)
    // If slippage check fails, still allow closing (fallback)
    onProceedDirectly(positionId)
  }
}
