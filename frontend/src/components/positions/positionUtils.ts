import type { ISeriesApi, SeriesType } from 'lightweight-charts'
import type { Position, SafetyOrderPlan, StrategyConfig } from '../../types'

// Fee adjustment for profit targets
// Default taker fee rate — varies by exchange:
//   Coinbase: ~0.6%, ByBit: ~0.1%, MT5: commission-based
// To achieve X% NET profit after sell fees: gross_target = (1 + X%) / (1 - sell_fee)
export const SELL_FEE_RATE = 0.006 // Default (Coinbase) taker fee

// Exchange-specific fee rates
export const EXCHANGE_FEE_RATES: Record<string, number> = {
  coinbase: 0.006,
  bybit: 0.001,
  mt5_bridge: 0.0005,
}

export const getSellFeeRate = (exchange?: string): number =>
  EXCHANGE_FEE_RATES[exchange || 'coinbase'] ?? SELL_FEE_RATE

// Helper to calculate fee-adjusted profit target multiplier
export const getFeeAdjustedProfitMultiplier = (
  desiredNetProfitPercent: number,
  exchange?: string
): number => {
  const feeRate = getSellFeeRate(exchange)
  const netMultiplier = 1 + (desiredNetProfitPercent / 100)
  return netMultiplier / (1 - feeRate)
}

export interface FeeCalibrationInput {
  /** Quote basis the entry fee was paid on: longs total_quote_spent, shorts short_total_sold_quote. */
  spent: number
  entryFeesQuote?: number | null
  fallbackFeeRate?: number
}

/**
 * Per-leg fee rate calibrated from the entry leg actually paid, falling back
 * to the taker rate with no recorded entry fee. Mirrors the backend authority
 * `position_exit_fee_rate` (backend/app/services/pnl_service.py), including
 * its short basis (shorts calibrate against the sold quote, never
 * total_quote_spent). Single home for the calibration — no inline copies.
 */
export const resolveFeeRate = ({
  spent,
  entryFeesQuote = 0,
  fallbackFeeRate = SELL_FEE_RATE,
}: FeeCalibrationInput): number => {
  const fees = entryFeesQuote || 0
  return spent > 0 && fees > 0 ? fees / spent : (fallbackFeeRate ?? SELL_FEE_RATE)
}

export interface NetClosePreviewInput {
  limitPrice: number
  baseAmount: number
  quoteSpent: number
  entryFeesQuote?: number
  fallbackFeeRate?: number
}

export interface NetClosePreview {
  grossProceeds: number
  feeRate: number
  exitFeeEstimate: number
  costBasis: number
  netProfit: number
  netProfitPct: number
}

/**
 * Net P/L preview for closing a LONG at a limit price, mirroring the
 * backend authority `calculate_profit` (backend/app/services/pnl_service.py):
 * exit fee calibrated from the entry leg actually paid, falling back to the
 * taker rate with no recorded entry fee. Live-edit preview only — realized
 * values always come from the backend. Covered by a TSxPY parity test.
 */
export const estimateNetClosePreview = ({
  limitPrice,
  baseAmount,
  quoteSpent,
  entryFeesQuote = 0,
  fallbackFeeRate = SELL_FEE_RATE,
}: NetClosePreviewInput): NetClosePreview => {
  const spent = quoteSpent || 0
  const entryFees = entryFeesQuote || 0
  const feeRate = resolveFeeRate({ spent, entryFeesQuote: entryFees, fallbackFeeRate })
  const grossProceeds = limitPrice * baseAmount
  const exitFeeEstimate = grossProceeds * feeRate
  const costBasis = spent + entryFees
  const netProfit = grossProceeds - exitFeeEstimate - costBasis
  const netProfitPct = costBasis > 0 ? (netProfit / costBasis) * 100 : 0
  return { grossProceeds, feeRate, exitFeeEstimate, costBasis, netProfit, netProfitPct }
}

/**
 * Fee-adjusted breakeven price for a LONG: the price at which closing nets
 * exactly zero (proceeds net of exit fee cover spent + entry fees).
 *
 * Same calibration as `estimateNetClosePreview` (entry leg actually paid,
 * taker-rate fallback) — no new fee math, just the closed-form inverse:
 * P = costBasis / (base * (1 - f)). Null when uncomputable (no base,
 * degenerate fee rate, non-positive cost) so callers fall back to the
 * un-banded rendering instead of drawing a bogus line.
 */
export interface CoverBreakevenInput {
  baseSold: number
  soldQuote: number
  entryFeesQuote?: number | null
  fallbackFeeRate?: number
}

/**
 * Fee-adjusted cover-breakeven for a SHORT: the price at which buying back
 * nets exactly zero (sold quote minus entry fees covers the cover cost plus
 * the calibrated exit fee). Mirrors the backend authority `calculate_profit`
 * short branch (backend/app/services/pnl_service.py). Null when uncomputable
 * (no base, fees eat the proceeds, degenerate rate) so callers fall back to
 * the un-banded rendering instead of drawing a bogus line.
 */
export const coverBreakevenPrice = ({
  baseSold,
  soldQuote,
  entryFeesQuote = 0,
  fallbackFeeRate = SELL_FEE_RATE,
}: CoverBreakevenInput): number | null => {
  const sold = soldQuote || 0
  const entryFees = entryFeesQuote || 0
  const feeRate = resolveFeeRate({ spent: sold, entryFeesQuote: entryFees, fallbackFeeRate })
  const netProceeds = sold - entryFees
  if (!(baseSold > 0) || !(netProceeds > 0) || !(feeRate < 1)) return null
  return netProceeds / baseSold / (1 + feeRate)
}

export interface TakeProfitFallbackInput {
  entryPrice: number
  /** Configured net target percent (take_profit_percentage). */
  targetPct: number
  /** Quote basis for fee calibration: longs total_quote_spent, shorts short_total_sold_quote. */
  quoteSpent?: number | null
  entryFeesQuote?: number | null
  fallbackFeeRate?: number
}

/**
 * The ONE converged MP fallback, keyed to `tp_min_profit_price` semantics:
 * entry * (1+f)(1+t)/(1-f) with the fee rate calibrated from the entry leg
 * actually paid (flat taker fallback with no recorded fee) — the closed form
 * of the backend `fee_adjusted_tp_floor` for spent/base == entry. Used by the
 * PriceBar, the DealChart TP line + distance readout, and the PositionCard MP
 * label alike, so every fallback marks the same price. Not a trigger, only
 * the display fallback when the payload lacks the backend net price.
 */
export const takeProfitFallbackPrice = ({
  entryPrice,
  targetPct,
  quoteSpent = 0,
  entryFeesQuote = 0,
  fallbackFeeRate = SELL_FEE_RATE,
}: TakeProfitFallbackInput): number => {
  const feeRate = resolveFeeRate({
    spent: quoteSpent || 0,
    entryFeesQuote: entryFeesQuote || 0,
    fallbackFeeRate,
  })
  const t = targetPct / 100
  if (!(feeRate >= 0) || !(feeRate < 1)) return entryPrice * (1 + t)
  return entryPrice * ((1 + feeRate) * (1 + t) / (1 - feeRate))
}

export interface FxFillSpanInput {
  entryPosition: number
  currentPosition: number
  breakevenPosition: number | null | undefined
  direction: 'long' | 'short' | string
}

/**
 * Canvas fill span for the fx layer: the earned fill starts at breakeven, so
 * the fee-coverage zone paints bare track (neutral) instead of an unearned
 * fill; inside the zone the span collapses to zero. Loss spans and the
 * unmeasurable/short-circuit cases keep entry->current exactly as before.
 * Pure geometry — unit-tested, no DOM.
 */
export const fxFillSpan = ({
  entryPosition,
  currentPosition,
  breakevenPosition,
  direction,
}: FxFillSpanInput): { start: number; width: number } => {
  const start0 = Math.min(entryPosition, currentPosition)
  const width0 = Math.abs(currentPosition - entryPosition)
  const be = breakevenPosition
  if (be == null) return { start: start0, width: width0 }
  const isLong = (direction ?? 'long') === 'long'
  const bandActive = isLong ? be > entryPosition : be < entryPosition
  if (!bandActive) return { start: start0, width: width0 }
  if (isLong) {
    if (currentPosition > be) return { start: be, width: currentPosition - be }
    if (currentPosition > entryPosition) return { start: be, width: 0 }
    return { start: start0, width: width0 }
  }
  if (currentPosition < be) return { start: currentPosition, width: be - currentPosition }
  if (currentPosition < entryPosition) return { start: be, width: 0 }
  return { start: start0, width: width0 }
}

/** Minimum bar-% gap a wide below-bar label (bottom current/target) must
 * keep from the BE tick before the BE label yields. The tick itself always
 * renders with the tooltip; only the text hides. */
export const BE_LABEL_GAP = 8

/** Same, for the tiny two-row-staggered SO ticks (they only ever graze). */
export const BE_SO_GAP = 4

/**
 * Whether the BE label must hide to avoid an unreadable overlap: true when
 * any neighbor sits within `gap` bar-%. Callers pass the current/target
 * positions only when those labels render on the bottom row (top-row labels
 * never share the BE row), and the SO tick positions with BE_SO_GAP.
 */
export const beLabelHidden = (
  bePosition: number,
  neighborPositions: number[],
  gap: number = BE_LABEL_GAP,
): boolean =>
  neighborPositions.some((n) => Math.abs(bePosition - n) < gap)

/** Bar-% from either edge inside which a centered price-bar label can spill
 * past the card: labels render centered on their tick, so a label up to
 * ~40% of the bar's width only stays inside while its tick sits at least
 * this far from the edge. */
export const LABEL_EDGE_PCT = 20

/**
 * Transform that keeps a price-bar label inside the bar. Mid-track labels
 * stay centered on their tick (undefined); within LABEL_EDGE_PCT of an edge
 * the label shifts by half its own width so it hangs off the tick's inner
 * side — left edge at the tick near the left edge, right edge at the tick
 * near the right edge. Only the label moves; the tick stays at the true
 * price position.
 */
export const priceBarLabelShift = (positionPct: number): string | undefined =>
  positionPct <= LABEL_EDGE_PCT
    ? 'translateX(50%)'
    : positionPct >= 100 - LABEL_EDGE_PCT
      ? 'translateX(-50%)'
      : undefined

export interface BreakevenInput {
  baseAmount: number
  quoteSpent: number
  entryFeesQuote?: number
  fallbackFeeRate?: number
}

export const feeAdjustedBreakevenPrice = ({
  baseAmount,
  quoteSpent,
  entryFeesQuote = 0,
  fallbackFeeRate = SELL_FEE_RATE,
}: BreakevenInput): number | null => {
  const spent = quoteSpent || 0
  const entryFees = entryFeesQuote || 0
  const feeRate = resolveFeeRate({ spent, entryFeesQuote: entryFees, fallbackFeeRate })
  const costBasis = spent + entryFees
  if (!(baseAmount > 0) || !(costBasis > 0) || !(feeRate < 1)) return null
  return costBasis / baseAmount / (1 - feeRate)
}

export interface PrimedInput {
  direction: 'long' | 'short' | string
  entryPrice: number
  currentPrice: number
  /** Fee-adjusted gross price at which the bot would execute the TP sell. */
  executionPrice: number
  /** Max fractional distance below/above execution that still reads as primed. */
  band?: number
  /**
   * Whether the bot's non-price exit criteria are currently met (default true).
   * Pass false to keep the glow dark: a price near the target only means
   * "likely profitable if it closes" when everything else already agrees.
   */
  criteriaMet?: boolean
}

/**
 * Whether the bot's take-profit also waits on exit conditions (not just price).
 * Mirrors the backend mode inference in IndicatorBasedStrategy: an explicit
 * ``take_profit_mode``, else trailing flag, else ``min_profit_for_conditions``
 * (minimum mode), else fixed. Only minimum mode needs conditions.
 */
export const takeProfitNeedsCriteria = (config: {
  take_profit_mode?: string | null
  trailing_take_profit?: boolean | null
  min_profit_for_conditions?: number | null
}): boolean => {
  const mode =
    config.take_profit_mode ??
    (config.trailing_take_profit
      ? 'trailing'
      : config.min_profit_for_conditions != null
        ? 'minimum'
        : 'fixed')
  return mode === 'minimum'
}

/**
 * Whether take-profit is "primed": the price is close enough to the
 * fee-adjusted execution price that a modest move in the sell direction
 * could close the position. Display-only — a flash move past it can still
 * land below net profit after fees/slippage, so this is never a guarantee.
 * Just above the raw target but below the fee-adjusted execution price
 * stays dark, as do positions past execution or out of the profit zone.
 */
export const isTakeProfitPrimed = ({
  direction,
  entryPrice,
  currentPrice,
  executionPrice,
  band = 0.005,
  criteriaMet = true,
}: PrimedInput): boolean => {
  if (!criteriaMet) return false
  if (
    !Number.isFinite(entryPrice) ||
    !Number.isFinite(currentPrice) ||
    !Number.isFinite(executionPrice) ||
    !Number.isFinite(band) ||
    entryPrice <= 0 ||
    executionPrice <= 0 ||
    band < 0
  ) {
    return false
  }
  if (direction === 'short') {
    if (currentPrice >= entryPrice || currentPrice <= executionPrice) return false
    return (currentPrice - executionPrice) / executionPrice <= band
  }
  if (currentPrice < entryPrice || currentPrice >= executionPrice) return false
  return (executionPrice - currentPrice) / executionPrice <= band
}

// Get take profit percentage from position config (frozen at position open) or bot config
export const getTakeProfitPercent = (
  position: Position,
  bot: { strategy_config?: StrategyConfig } | null | undefined
): number => {
  return position.strategy_config_snapshot?.take_profit_percentage
    ?? position.strategy_config_snapshot?.min_profit_percentage
    ?? bot?.strategy_config?.take_profit_percentage
    ?? bot?.strategy_config?.min_profit_percentage
    ?? 2.0 // Default 2% if not configured
}

export interface IndicatorConfig {
  id: string
  name: string
  type: string
  enabled: boolean
  settings: Record<string, unknown>
  color?: string
  series?: ISeriesApi<SeriesType>[]
}

// Utility functions for price formatting
export const getQuoteCurrency = (productId: string) => {
  const quote = productId?.split('-')[1] || 'BTC'
  return {
    symbol: quote,
    decimals: getQuotePrecision(quote)
  }
}

export const getBaseCurrency = (productId: string) => {
  const base = productId?.split('-')[0] || 'ETH'
  return {
    symbol: base,
    // Stablecoin holdings are dollar values: 2 decimals. Other coins keep 6.
    decimals: STABLE_QUOTE_CURRENCIES.includes(base) ? 2 : 6
  }
}

// Stable-denominated prices keep the screen quiet: over 10 → 2 decimals;
// 1–10 → out to the tick (capped at 4 decimals, trailing zeros stripped);
// under 1 → 4 significant digits so a nonzero price never renders as
// 0.00; exactly 0 → '0.00'.
const formatStablePriceValue = (price: number): string => {
  if (price === 0) return '0.00'
  const sign = price < 0 ? '-' : ''
  const abs = Math.abs(price)
  if (abs > 10) return `${sign}${abs.toFixed(2)}`
  if (abs >= 1) return `${sign}${trimTrailingZeros(abs.toFixed(4))}`
  return `${sign}${fourSignificantDigits(abs)}`
}

// '3.7000' → '3.7'; '10.0000' → '10'. At least one digit always remains.
const trimTrailingZeros = (fixed: string): string =>
  fixed.includes('.') ? fixed.replace(/0+$/, '').replace(/\.$/, '') : fixed

// Four significant digits in plain notation (never exponential, no trailing
// zeros — so a value like 0.0012 never renders as '0.001200').
const fourSignificantDigits = (value: number): string => {
  const precise = value.toPrecision(4)
  if (!/[eE]/.test(precise)) return trimTrailingZeros(precise)
  const parts = precise.split(/[eE]/)
  const exp = parseInt(parts[1], 10)
  const digits = parts[0].replace('.', '')
  if (exp < 0) return trimTrailingZeros(`0.${'0'.repeat(-exp - 1)}${digits}`)
  return `${digits}${'0'.repeat(exp - digits.length + 1)}`
}

export const formatPrice = (price: number, productId: string = 'ETH-BTC') => {
  const { symbol, decimals } = getQuoteCurrency(productId)
  if (STABLE_QUOTE_CURRENCIES.includes(symbol)) {
    const rendered = formatStablePriceValue(price)
    return symbol === 'USD' ? `$${rendered}` : `${rendered} ${symbol}`
  }
  return `${price.toFixed(decimals)} ${symbol}`
}

export const formatBaseAmount = (amount: number, productId: string = 'ETH-BTC') => {
  const { symbol, decimals } = getBaseCurrency(productId)
  return `${amount.toFixed(decimals)} ${symbol}`
}

export const formatQuoteAmount = (amount: number, productId: string) => {
  const { symbol, decimals } = getQuoteCurrency(productId)
  // A nonzero stable remainder below a cent (dust) must never collapse to
  // '0.00' — extend the stable-price approach so the real value shows.
  if (STABLE_QUOTE_CURRENCIES.includes(symbol) && amount !== 0 && Math.abs(amount) < 0.01) {
    return `${formatStablePriceValue(amount)} ${symbol}`
  }
  return `${amount.toFixed(decimals)} ${symbol}`
}

// Exchange minimum notional (USD) below which a remainder can't be placed as
// its own order. Mirrors the backend floor EXCHANGE_MIN_USD
// (backend/app/services/rebalance/rebalance_planning.py).
export const EXCHANGE_MIN_NOTIONAL_USD = 1.0

// True when a live exit order (backend order_kind 'Exit') is resting —
// i.e. a limit close is in flight even without the closing_via_limit flag
// (market closes are synchronous and never set that flag).
export const hasLiveExitOrder = (position: Pick<Position, 'live_orders'>): boolean =>
  (position.live_orders ?? []).some((o) => o.order_kind?.toLowerCase() === 'exit')

// True when an exit is pending: limit close in flight (closing_via_limit) or
// a live exit order resting in live_orders. The 3Commas-style transitional
// state — the deal is neither normally open nor closed.
export const isExitPending = (
  position: Pick<Position, 'closing_via_limit' | 'live_orders'>
): boolean => !!position.closing_via_limit || hasLiveExitOrder(position)

// Remaining base still held: the unfilled exit amount when a limit close is
// in flight, otherwise everything acquired.
export const getRemainingBaseAmount = (
  position: Pick<Position, 'limit_order_details' | 'total_base_acquired'>
): number => position.limit_order_details?.remaining_amount ?? position.total_base_acquired ?? 0

// Quote value converted to a USD notional for minimum-size comparison:
// USD-pegged quotes are 1:1, BTC converts via btcUsdPrice, ETH via
// ethUsdPrice. Anything else has no reliable conversion here — returns null
// so callers never flag it (and never treat unknown as a 0 dust value).
export const toUsdNotional = (
  quoteValue: number,
  quoteCurrency: string,
  btcUsdPrice?: number | null,
  ethUsdPrice?: number | null
): number | null => {
  if (!Number.isFinite(quoteValue)) return null
  if (STABLE_QUOTE_CURRENCIES.includes(quoteCurrency)) return quoteValue
  if (quoteCurrency === 'BTC' && typeof btcUsdPrice === 'number' && btcUsdPrice > 0) {
    return quoteValue * btcUsdPrice
  }
  if (quoteCurrency === 'ETH' && typeof ethUsdPrice === 'number' && ethUsdPrice > 0) {
    return quoteValue * ethUsdPrice
  }
  return null
}

// True when a remaining value is dust: positive but below the exchange
// minimum notional, so it can never fill as its own order.
export const isDustQuoteValue = (
  quoteValueUsd: number,
  minNotionalUsd: number = EXCHANGE_MIN_NOTIONAL_USD
): boolean =>
  Number.isFinite(quoteValueUsd) && quoteValueUsd > 0 && quoteValueUsd < minNotionalUsd

// Dust chip label with the real sub-cent value, e.g. 'Dust • $0.0012'.
// Never promises an auto-close: nothing closes positions on its own.
export const formatDustLabel = (quoteValue: number, productId: string): string => {
  const { symbol } = getQuoteCurrency(productId)
  const rendered = STABLE_QUOTE_CURRENCIES.includes(symbol)
    ? `$${formatPriceForQuote(quoteValue, symbol)}`
    : formatQuoteAmount(quoteValue, productId)
  return `Dust • ${rendered} — below minimum`
}

// Quote currencies pegged 1:1 to USD. Amounts in these display with
// 2 decimals; prices follow formatStablePriceValue. Crypto quotes use 8.
export const STABLE_QUOTE_CURRENCIES = ['USD', 'USDT', 'USDC']

// Single source of truth for amount display precision (and price-input
// step sizes), keyed on the quote-currency symbol.
export const getQuotePrecision = (quoteCurrency: string): number =>
  STABLE_QUOTE_CURRENCIES.includes(quoteCurrency) ? 2 : 8

// Format a bare price (no currency symbol): stable quotes follow the
// stable price rule, crypto quotes keep 8 decimals.
export const formatPriceForQuote = (price: number, quoteCurrency: string): string =>
  STABLE_QUOTE_CURRENCIES.includes(quoteCurrency)
    ? formatStablePriceValue(price)
    : price.toFixed(getQuotePrecision(quoteCurrency))

// ─── Safety Order Level Calculation ──────────────────────────────────────────
// Mirrors backend: indicator_based.py _get_dca_reference_price() +
// calculate_safety_order_price(). Used by chart to draw accurate SO lines.

export interface SOLevel {
  soNumber: number      // Absolute SO number (1-based, from start of deal)
  triggerPrice: number
}

/**
 * Calculate remaining unfilled safety order trigger prices for a position.
 *
 * Uses strategy_config_snapshot so lines match the FROZEN config at deal open,
 * not the current bot settings. Respects dca_target_reference, step_scale
 * (geometric spacing), and skips SOs already filled (trade_count - 1).
 */
export function calculateSOLevels(position: Position): SOLevel[] {
  const cfg = position.strategy_config_snapshot
  const lockedTargets = position.safety_order_plan?.targets
  if (lockedTargets && lockedTargets.length > 0) {
    const maxSafetyOrders = position.safety_order_plan?.max_safety_orders
      ?? cfg?.max_safety_orders
      ?? lockedTargets.length
    const safetyOrdersFilled = position.safety_orders_deployed
      ?? Math.max(0, (position.trade_count ?? 1) - 1)
    return lockedTargets
      .filter((target) => target.order_number > safetyOrdersFilled && target.order_number <= maxSafetyOrders)
      .map((target) => ({ soNumber: target.order_number, triggerPrice: target.price }))
  }

  if (!cfg) return []

  const priceDeviation: number = cfg.price_deviation ?? 0
  const maxSafetyOrders: number = cfg.max_safety_orders ?? 0
  if (!priceDeviation || !maxSafetyOrders) return []

  const stepScale: number = cfg.safety_order_step_scale ?? 1.0
  const dcaReference: string = cfg.dca_target_reference ?? 'average_price'
  const direction: string = position.direction ?? 'long'

  // Pick reference price per dca_target_reference config
  let referencePrice: number
  if (dcaReference === 'base_order') {
    referencePrice = position.first_buy_price ?? position.average_buy_price
  } else if (dcaReference === 'last_buy') {
    referencePrice = position.last_buy_price ?? position.average_buy_price
  } else {
    referencePrice = position.average_buy_price
  }
  if (!referencePrice) return []

  // SO levels already filled. Prefer the backend's authoritative count
  // (safety_orders_deployed), which sums cascade levels; fall back to
  // trade_count - 1 (one base order) which undercounts cascades.
  const safetyOrdersFilled = position.safety_orders_deployed
    ?? Math.max(0, (position.trade_count ?? 1) - 1)

  const levels: SOLevel[] = []
  for (let soNum = safetyOrdersFilled + 1; soNum <= maxSafetyOrders; soNum++) {
    let totalDeviation: number
    if (stepScale === 1.0) {
      totalDeviation = priceDeviation * soNum
    } else {
      totalDeviation = priceDeviation * (Math.pow(stepScale, soNum) - 1) / (stepScale - 1)
    }

    const triggerPrice = direction === 'long'
      ? referencePrice * (1 - totalDeviation / 100)
      : referencePrice * (1 + totalDeviation / 100)

    levels.push({ soNumber: soNum, triggerPrice })
  }
  return levels
}

// O(d) DCA price calculation — replaces the O(d²) nested loop in PriceBar.tsx.
// Uses the closed-form geometric series sum instead of accumulating per-level.
// Direction-aware like calculateSOLevels and the backend authority
// `safety_order_price_from_deviation` (backend/app/strategies/safety_order_spacing.py):
// longs ladder below entry, shorts ladder above. Defaults to 'long' so
// existing long-only callers keep their prices.
export function calculateDCAPrices(
  completedDCAs: number,
  maxDCAOrders: number,
  priceDeviation: number,
  stepScale: number,
  referencePrice: number,
  direction: string = 'long',
): { level: number; price: number }[] {
  const prices: { level: number; price: number }[] = []
  for (let dcaNum = completedDCAs + 1; dcaNum <= maxDCAOrders; dcaNum++) {
    const totalDeviation = stepScale === 1.0
      ? priceDeviation * dcaNum
      : priceDeviation * (Math.pow(stepScale, dcaNum) - 1) / (stepScale - 1)
    const price = direction === 'short'
      ? referencePrice * (1 + totalDeviation / 100)
      : referencePrice * (1 - totalDeviation / 100)
    prices.push({ level: dcaNum, price })
  }
  return prices
}

// Levels added after a locked ATR plan (e.g. later grace orders), derived from
// the plan's frozen base_deviation_pct / step_scale — ATR is never recomputed.
// Frontend mirror of the engine's target_price_from_plan
// (backend/app/strategies/safety_order_spacing.py): stored targets win, so
// only order numbers missing from the plan derive here. Non-finite or
// non-positive inputs yield no levels (callers keep stored-targets-only).
export function lockedPlanGraceLevels(
  plan: SafetyOrderPlan | null | undefined,
  completedOrders: number,
  effectiveMaxOrders: number,
  fallbackEntryPrice: number,
  direction?: string | null,
): { level: number; price: number }[] {
  if (!plan) return []
  const seen = new Set<number>()
  for (const target of plan.targets ?? []) seen.add(target.order_number)
  const baseDev = Number(plan.base_deviation_pct)
  if (!Number.isFinite(baseDev)) return []
  // The engine treats a falsy step_scale as 1.0; other garbage skips derivation.
  const scaleParsed = Number(plan.step_scale ?? 1.0)
  if (!Number.isFinite(scaleParsed)) return []
  const scale = scaleParsed === 0 ? 1.0 : scaleParsed
  if (scale <= 0) return []
  const planEntry = Number(plan.entry_price)
  const ref = Number.isFinite(planEntry) && planEntry > 0
    ? planEntry
    : Number(fallbackEntryPrice)
  if (!Number.isFinite(ref) || ref <= 0) return []
  const side = direction ?? plan.direction ?? 'long'
  const levels: { level: number; price: number }[] = []
  for (let n = completedOrders + 1; n <= effectiveMaxOrders; n++) {
    if (seen.has(n)) continue
    const totalDev = scale === 1.0
      ? baseDev * n
      : baseDev * (Math.pow(scale, n) - 1) / (scale - 1)
    if (!Number.isFinite(totalDev)) continue
    const price = side === 'short'
      ? ref * (1 + totalDev / 100)
      : ref * (1 - totalDev / 100)
    if (!Number.isFinite(price) || price <= 0) continue
    levels.push({ level: n, price })
  }
  return levels
}

/**
 * Human label for a safety-order trade, numbered by absolute SO level. When a
 * cascade fills several levels in one order (`levels` > 1), the label lists all
 * of them, e.g. "Safety Order #1 & #2" or "Safety Order #1, #2, & #3".
 *
 * @param start  the first SO level this trade covers (1-based)
 * @param levels how many consecutive SO levels it covers (>= 1)
 */
export function formatSafetyOrderLabel(start: number, levels: number): string {
  const nums = Array.from({ length: Math.max(1, levels) }, (_, i) => `#${start + i}`)
  if (nums.length === 1) return `Safety Order ${nums[0]}`
  if (nums.length === 2) return `Safety Order ${nums[0]} & ${nums[1]}`
  return `Safety Order ${nums.slice(0, -1).join(', ')}, & ${nums[nums.length - 1]}`
}
