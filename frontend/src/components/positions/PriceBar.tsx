/**
 * Price Bar Component (Memoized)
 *
 * Displays price visualization with entry, current, target, and DCA levels.
 * Memoized to avoid recalculating complex price positions on every render.
 */

import { memo, useEffect, useMemo, useRef, useState, useLayoutEffect } from 'react'
import { formatPrice, calculateDCAPrices } from './index'
import {
  BE_SO_GAP,
  beLabelHidden,
  coverBreakevenPrice,
  feeAdjustedBreakevenPrice,
  fxFillSpan,
  getFeeAdjustedProfitMultiplier,
  isExitPending,
  isTakeProfitPrimed,
  lockedPlanGraceLevels,
  priceBarLabelShift,
  takeProfitFallbackPrice,
  takeProfitNeedsCriteria,
} from './positionUtils'
import { PRIMED_GLOW_EVENT, isPrimedGlowEnabled } from './primedGlow'
import { usePriceBarEffects } from './priceBarEffects'
import { PriceBarFx } from './priceBarFx/PriceBarFx'
import { seedFromId } from './priceBarFx/personality'
import { fxHeadroom } from './priceBarFx/sim'
import { HEAT_SLIDER_DEFAULT, fireProgress, freezeDepth, intensities, isVisuallyActive, profitMultiple } from './priceBarFx/ramps'
import type { Position, StrategyConfig } from '../../types'
import type { CachedPnL } from '../../pages/positions/helpers'

interface PriceBarProps {
  position: Position
  currentPrice: number
  pnl: CachedPnL | null | undefined
  strategyConfig: StrategyConfig
  /**
   * Page-wide cap on how many upcoming safety/grace levels the bar draws.
   * 'all' (default) keeps the full ladder; a number keeps breached levels
   * plus the next N below them, so far-off grace orders stop compressing
   * the bar.
   */
  soDisplayLimit?: number | 'all'
}

export const PriceBar = memo(({ position, currentPrice: _currentPrice, pnl, strategyConfig, soDisplayLimit = 'all' }: PriceBarProps) => {
  // Memoize all price calculations to avoid recalculating on every render
  const priceData = useMemo(() => {
    if (!pnl) return null

    // Entry anchor: average buy for longs; the populated short-sell average
    // for shorts (average_buy_price stays 0 on short positions — the long
    // field is unpopulated there, never a zero anchor).
    const isLongEntry = (position.direction ?? 'long') === 'long'
    const entryPrice = isLongEntry
      ? position.average_buy_price
      : (position.short_average_sell_price ?? position.average_buy_price)

    // Don't render price markers for new positions with no fills yet
    if (!entryPrice || entryPrice === 0) {
      return null
    }

    const currentPriceValue = pnl.currentPrice
    // Match the deal chart's take-profit target: prefer take_profit_percentage, then
    // min_profit_percentage (the chart's getTakeProfitPercent uses the same priority).
    // Using min_profit alone showed a different TP marker than the chart line.
    const minProfitPercent =
      strategyConfig.take_profit_percentage ?? strategyConfig.min_profit_percentage ?? 1.5
    const isLong = (position.direction ?? 'long') === 'long'
    const grossTargetPrice = entryPrice * (1 + minProfitPercent / 100)
    // Longs mark the backend gate's own net-of-fees trigger price (the price
    // the engine actually sells at); the ONE converged fallback mirrors the
    // gate's own floor when the payload lacks it. Shorts keep the gross
    // target (the gate — and tp_min_profit_price — are long-only).
    const targetPrice = isLong
      ? position.tp_min_profit_price ?? takeProfitFallbackPrice({
        entryPrice,
        targetPct: minProfitPercent,
        quoteSpent: position.total_quote_spent ?? 0,
        entryFeesQuote: position.entry_fees_quote ?? 0,
      })
      : grossTargetPrice
    // Fee-adjusted breakeven: longs below it (shorts above their cover
    // breakeven) net a loss on close. Null when uncomputable — the bar then
    // keeps the single-fill rendering.
    const breakevenPrice = isLong
      ? feeAdjustedBreakevenPrice({
        baseAmount: position.total_base_acquired ?? 0,
        quoteSpent: position.total_quote_spent ?? 0,
        entryFeesQuote: position.entry_fees_quote ?? 0,
      })
      : coverBreakevenPrice({
        baseSold: position.short_total_sold_base ?? 0,
        soldQuote: position.short_total_sold_quote ?? 0,
        entryFeesQuote: position.entry_fees_quote ?? 0,
      })

    // Calculate DCA levels using price_deviation and step_scale
    const priceDeviation = strategyConfig.price_deviation || 2.0
    const stepScale = strategyConfig.safety_order_step_scale || 1.0
    const configuredMaxDCA = strategyConfig.max_safety_orders || 3
    // Grace (bonus) SOs fire after the configured ones; extend the ladder past
    // the configured max so the price bar still shows the levels a deal can
    // reach. Grace levels are flagged below and drawn in amber (matching the
    // deal chart) — they're excluded from budget but DO still trigger.
    const graceDCAOrders = strategyConfig.grace_safety_orders || 0
    const maxDCAOrders = configuredMaxDCA + graceDCAOrders
    // Prefer the backend's authoritative count (sums cascade levels); fall back
    // to trade_count - 1 (one base order), which undercounts cascades.
    const completedDCAs = position.safety_orders_deployed
      ?? Math.max(0, (position.trade_count || 0) - 1)

    // Use the correct reference price based on config
    // base_order: first buy price, average_price: average entry, last_buy: last buy price
    const dcaTargetRef = strategyConfig.dca_target_reference || 'average_price'
    let referencePrice = entryPrice // default: average_price
    if (dcaTargetRef === 'base_order' && position.first_buy_price) {
      referencePrice = position.first_buy_price
    } else if (dcaTargetRef === 'last_buy' && position.last_buy_price) {
      referencePrice = position.last_buy_price
    }
    // For average_price or if first/last prices not available, use entryPrice (average)

    // Locked ATR targets (frozen at base-order fill) win over live deviation math.
    // Levels added after the lock (e.g. grace orders) derive from the plan's
    // frozen ATR params — mirroring the engine, ATR is never recomputed.
    const lockedTargets = position.safety_order_plan?.targets
    const allDcaPrices = lockedTargets && lockedTargets.length > 0
      ? [
        ...lockedTargets
          .filter((target) => target.order_number > completedDCAs)
          .map((target) => ({ level: target.order_number, price: target.price })),
        ...lockedPlanGraceLevels(
          position.safety_order_plan,
          completedDCAs,
          maxDCAOrders,
          referencePrice,
          position.direction,
        ),
      ].sort((a, b) => a.level - b.level)
      : calculateDCAPrices(completedDCAs, maxDCAOrders, priceDeviation, stepScale, referencePrice, position.direction)

    // Page-wide "next N" cap: the array is already ordered nearest-first, so
    // slicing keeps the upcoming levels and drops the far-off tail. Levels the
    // price has already reached always stay visible, even past the cap
    // — hiding a breached threshold would mislead about filled-vs-pending.
    // Breach side is direction-aware: longs breach as the price falls to/below
    // a level, shorts as it rises to/above one.
    const isShortLadder = (position.direction ?? 'long') === 'short'
    let breachedCount = 0
    while (
      breachedCount < allDcaPrices.length &&
      (isShortLadder
        ? allDcaPrices[breachedCount].price <= currentPriceValue
        : allDcaPrices[breachedCount].price >= currentPriceValue)
    ) {
      breachedCount++
    }
    // The "up to N" cap applies to the levels BELOW the breached ones: every
    // breached threshold stays visible, plus the next N unbreached levels.
    const upcomingCount = soDisplayLimit === 'all'
      ? allDcaPrices.length - breachedCount
      : Math.min(soDisplayLimit, allDcaPrices.length - breachedCount)
    const dcaPrices = allDcaPrices.slice(0, breachedCount + upcomingCount)
    const hiddenDcaCount = allDcaPrices.length - dcaPrices.length

    // Get lowest VISIBLE DCA price for range calculation, so hidden far-off
    // levels don't compress the bar into the screenshot's flat line.
    const lowestDCAPrice = dcaPrices.length > 0 ? dcaPrices[dcaPrices.length - 1].price : null

    const defaultMin = entryPrice * 0.95
    const defaultMax = entryPrice * 1.05
    // Include lowest visible DCA price so every drawn level stays on the bar
    // (hidden far-off levels no longer stretch the range)
    const minPrice = lowestDCAPrice
      ? Math.min(defaultMin, currentPriceValue * 0.98, lowestDCAPrice * 0.98)
      : Math.min(defaultMin, currentPriceValue * 0.98)
    const maxPrice = Math.max(defaultMax, targetPrice * 1.01, currentPriceValue * 1.02)
    const priceRange = maxPrice - minPrice

    const entryPosition = ((entryPrice - minPrice) / priceRange) * 100
    const currentPosition = ((currentPriceValue - minPrice) / priceRange) * 100
    const targetPosition = ((targetPrice - minPrice) / priceRange) * 100
    const breakevenPosition = breakevenPrice != null
      ? ((breakevenPrice - minPrice) / priceRange) * 100
      : null

    // Gross fallback sign when no band is measurable: direction-aware so a
    // short falling below entry reads as profit. The band zones above are
    // net-based and take precedence whenever breakeven is measurable.
    const isProfit = isLong
      ? currentPriceValue >= entryPrice
      : currentPriceValue <= entryPrice
    const fillStart = Math.min(entryPosition, currentPosition)
    const fillWidth = Math.abs(currentPosition - entryPosition)

    // Collision detection - if labels are too close (< 15%), stagger them
    const buyCurrentGap = Math.abs(currentPosition - entryPosition)
    const currentTargetGap = Math.abs(targetPosition - currentPosition)
    const buyTargetGap = Math.abs(targetPosition - entryPosition)

    // Determine positioning: top or bottom
    const buyPos: 'top' | 'bottom' = 'top'
    let currentPos: 'top' | 'bottom' = 'top'
    let targetPos: 'top' | 'bottom' = 'top'

    // If buy and current are close, put current below
    if (buyCurrentGap < 15) {
      currentPos = 'bottom'
    }

    // If current and target are close, alternate
    if (currentTargetGap < 15) {
      if (currentPos === 'top') {
        targetPos = 'bottom'
      } else {
        targetPos = 'top'
      }
    }

    // If buy and target are close but current is far, alternate them
    if (buyTargetGap < 15 && buyCurrentGap >= 15 && currentTargetGap >= 15) {
      targetPos = 'bottom'
    }

    return {
      entryPrice,
      currentPriceValue,
      targetPrice,
      breakevenPrice,
      breakevenPosition,
      minProfitPercent,
      // Longs: the backend gate's own threshold (null -> NaN -> never primed). Shorts have no
      // backend value yet, so they keep the fee-only estimate.
      executionPrice: (position.direction ?? 'long') === 'long'
        ? position.tp_min_profit_price ?? Number.NaN
        : entryPrice * getFeeAdjustedProfitMultiplier(minProfitPercent),
      direction: position.direction ?? 'long',
      dcaPrices,
      hiddenDcaCount,
      configuredMaxDCA,
      minPrice,
      priceRange,
      entryPosition,
      currentPosition,
      targetPosition,
      isProfit,
      fillStart,
      fillWidth,
      buyPos,
      currentPos,
      targetPos,
    }
  }, [position, pnl, strategyConfig, soDisplayLimit])

  // buyPos/currentPos/targetPos above put each label above or below the bar
  // based on how far apart the levels are as a % of the bar width — but that
  // heuristic has no idea how WIDE the actual rendered label text is (price
  // precision varies a lot by pair), so two labels sharing the same side can
  // still visually collide even though their % gap looked "safe". Rather
  // than moving a label all the way to the opposite side of the bar, pull
  // the lower-priority one to a "near" tier — closer to the price line, with
  // a shorter tick and no margin — so it settles into its own row just
  // beneath the other label. Same two-tier stagger already used for the
  // SO/grace tick labels below the bar.
  const buyLabelRef = useRef<HTMLDivElement>(null)
  const currentLabelRef = useRef<HTMLDivElement>(null)
  const targetLabelRef = useRef<HTMLDivElement>(null)
  const [primedGlow, setPrimedGlow] = useState<boolean>(isPrimedGlowEnabled)
  useEffect(() => {
    const sync = () => setPrimedGlow(isPrimedGlowEnabled())
    window.addEventListener(PRIMED_GLOW_EVENT, sync)
    return () => window.removeEventListener(PRIMED_GLOW_EVENT, sync)
  }, [])
  const fx = usePriceBarEffects()
  const fxIntensity = useMemo(() => {
    if (!priceData) return null
    return intensities(
      priceData.isProfit,
      profitMultiple(priceData.currentPriceValue, priceData.entryPrice, position.tp_min_profit_price),
      freezeDepth(
        priceData.entryPrice,
        priceData.currentPriceValue,
        { mode: fx.freezeMode, pct: fx.fullFreezePct, atrMultiple: fx.fullFreezeAtr },
        position.atr_14,
      ),
      fireProgress(
        priceData.currentPriceValue,
        priceData.entryPrice,
        position.tp_min_profit_price,
        { mode: fx.fireMode, target: fx.fullFireTarget, atrMultiple: fx.fullFireAtr },
        position.atr_14,
      ),
      fx.heat / HEAT_SLIDER_DEFAULT,
    )
  }, [priceData, fx.heat, fx.fireMode, fx.fullFireTarget, fx.fullFireAtr, fx.fullFreezePct, fx.freezeMode, fx.fullFreezeAtr, position.tp_min_profit_price, position.atr_14])
  const takeProfitPrimed =
    primedGlow &&
    !!priceData &&
    isTakeProfitPrimed({
      direction: priceData.direction,
      entryPrice: priceData.entryPrice,
      currentPrice: priceData.currentPriceValue,
      executionPrice: priceData.executionPrice,
      // Minimum mode also waits on the exit conditions: glow only once the
      // engine reports them met (position.tp_condition_armed).
      criteriaMet: !takeProfitNeedsCriteria(strategyConfig) || position.tp_condition_armed === true,
    })

  const [tiers, setTiers] = useState<{ current: 'near' | 'far'; target: 'near' | 'far' }>(
    { current: 'far', target: 'far' }
  )
  // Identifies "this layout" so a tier pulled in for a past price snapshot
  // never stays stuck once the levels move somewhere that no longer collides.
  const revision = priceData
    ? `${priceData.buyPos}:${priceData.currentPos}:${priceData.targetPos}:`
      + `${priceData.entryPosition.toFixed(2)}:${priceData.currentPosition.toFixed(2)}:${priceData.targetPosition.toFixed(2)}`
    : null
  const lastRevisionRef = useRef<string | null>(null)
  // Caps how many tier changes a single layout is allowed to resolve. A rect
  // only reflects where a label is ACTUALLY painted right now, so a tier
  // change that just happened this pass can't be trusted for a same-pass
  // comparison — each pass below resolves at most one conflict and lets the
  // resulting re-render supply fresh, accurate rects for the next. That's
  // normally 1-3 passes; the cap just stops a pathological 3-way conflict
  // (all three labels want the same spot) from re-rendering forever.
  const passCountRef = useRef(0)

  useLayoutEffect(() => {
    if (!priceData || revision === null) return

    // Layout changed since the last measurement — drop any stale tier pull
    // and re-render with the plain heuristic guess before measuring again.
    if (lastRevisionRef.current !== revision) {
      lastRevisionRef.current = revision
      passCountRef.current = 0
      if (tiers.current !== 'far' || tiers.target !== 'far') {
        setTiers({ current: 'far', target: 'far' })
        return
      }
    }

    if (passCountRef.current >= 4) return

    const overlapsHorizontally = (a: DOMRect | null, b: DOMRect | null) =>
      !!a && !!b && a.left < b.right && a.right > b.left

    const buyRect = buyLabelRef.current?.getBoundingClientRect() ?? null
    const currentRect = currentLabelRef.current?.getBoundingClientRect() ?? null
    const targetRect = targetLabelRef.current?.getBoundingClientRect() ?? null

    const buySide = priceData.buyPos
    const currentSide = priceData.currentPos
    const targetSide = priceData.targetPos

    // Resolve exactly one conflict per pass, highest priority first (Buy is
    // the fixed anchor and always stays 'far'). Stopping after the first
    // change means every check always compares rects as they're actually
    // rendered right now, never a same-pass value that hasn't repainted yet.
    if (tiers.current === 'far' && currentSide === buySide && overlapsHorizontally(currentRect, buyRect)) {
      passCountRef.current += 1
      setTiers({ current: 'near', target: tiers.target })
      return
    }
    if (tiers.target === 'far' && targetSide === buySide && overlapsHorizontally(targetRect, buyRect)) {
      passCountRef.current += 1
      setTiers({ current: tiers.current, target: 'near' })
      return
    }
    if (tiers.target === 'far' && targetSide === currentSide && overlapsHorizontally(targetRect, currentRect)) {
      passCountRef.current += 1
      setTiers({ current: tiers.current, target: 'near' })
    }
  }, [priceData, revision, tiers])

  // Exit in flight (limit close or live exit order): the deal is in a
  // transitional pending state, so the bar is replaced by a slim pulsing
  // strip instead of a normal open-deal visualization.
  if (isExitPending(position)) {
    return (
      <div
        role="status"
        className="mb-1 flex items-center justify-center gap-2 rounded border border-blue-500/30 bg-blue-500/10 px-2 py-1 text-[11px] font-medium text-blue-300 animate-pulse"
      >
        Closing…
      </div>
    )
  }

  if (!pnl || !priceData) {
    return null
  }

  const buyPos = priceData.buyPos
  const currentPos = priceData.currentPos
  const targetPos = priceData.targetPos
  // "far" (the default) keeps the original tick+margin; "near" shortens both
  // so the label settles into its own row right against the price line.
  const tierClasses = (tier: 'near' | 'far', side: 'top' | 'bottom') => ({
    tick: tier === 'far' ? 'h-3' : 'h-1',
    margin: tier === 'far'
      ? (side === 'top' ? 'mb-0.5' : 'mt-0.5')
      : (side === 'top' ? 'mb-0' : 'mt-0'),
  })
  const fxActive = fx.enabled && !!fxIntensity && isVisuallyActive(fxIntensity)
  const clampPct = (v: number) => Math.max(0, Math.min(100, v))
  const segStyle = (from: number, to: number) => {
    const left = clampPct(from)
    return { left: `${left}%`, width: `${Math.max(0, Math.min(100 - left, to - from))}%` }
  }
  const primedTitle = takeProfitPrimed
    ? 'Take profit primed — a modest move could close this (not a guarantee)'
    : undefined
  // Honest-green band: longs with a measurable breakeven strictly above
  // entry (shorts mirrored: cover breakeven strictly below entry) split the
  // fill. Entry -> breakeven renders AMBER (fee coverage: gains here only
  // cover fees); green starts at breakeven, red on the loss side as today.
  // Under fx the amber leg stays a DOM element (the canvas starts at
  // breakeven); everything else renders today's single fill identically.
  const isShortBand = priceData.direction !== 'long'
  // Measurable fee band, independent of fx: longs with breakeven strictly
  // above entry (shorts mirrored below it). The fx canvas span starts at
  // breakeven, so under fx the amber stretch stays a DOM element underneath.
  const feeBandActive = priceData.breakevenPosition != null
    && priceData.breakevenPrice != null
    && (isShortBand
      ? priceData.breakevenPrice < priceData.entryPrice
      : priceData.breakevenPrice > priceData.entryPrice)
  const showFeeBand = !fxActive && feeBandActive
  // Net zone of the current price while the band is active: profit only past
  // breakeven (above for longs, below for shorts), loss only past entry on
  // the wrong side, fee-coverage in between. Null keeps the sign decisions
  // exactly as before.
  const bandZone: 'profit' | 'fee' | 'loss' | null = !showFeeBand ? null
    : !isShortBand
      ? (priceData.currentPosition <= priceData.entryPosition ? 'loss'
        : priceData.currentPosition <= (priceData.breakevenPosition as number) ? 'fee' : 'profit')
      : (priceData.currentPosition >= priceData.entryPosition ? 'loss'
        : priceData.currentPosition >= (priceData.breakevenPosition as number) ? 'fee' : 'profit')
  // Hover text for the amber fee-coverage stretch: what the zone is plus
  // how much of the price line it spans, in the market (quote) currency via
  // the existing formatPrice + this pair's quote, with the % width too.
  const feeZoneTitle = feeBandActive
    ? (() => {
      const bePrice = priceData.breakevenPrice as number
      const width = Math.abs(bePrice - priceData.entryPrice)
      const widthPct = (width / priceData.entryPrice) * 100
      return `Fee coverage zone \u2014 gains here only cover trading fees, not net profit yet (${formatPrice(width, position.product_id || 'ETH-BTC')}, ${widthPct.toFixed(2)}%)`
    })()
    : undefined
  const currentLabelColor = bandZone === 'fee' ? 'text-slate-400'
    : bandZone === 'profit' ? 'text-green-400'
    : bandZone === 'loss' ? 'text-red-400'
    : priceData.isProfit ? 'text-green-400' : 'text-red-400'
  const currentTickColor = bandZone === 'fee' ? 'bg-slate-400'
    : bandZone === 'profit' ? 'bg-green-400'
    : bandZone === 'loss' ? 'bg-red-400'
    : priceData.isProfit ? 'bg-green-400' : 'bg-red-400'
  const fillSegments: { key: string; className: string; style: { left: string; width: string }; title?: string }[] = (() => {
    const base = 'absolute h-full rounded-full'
    const glowClass = !fxActive && takeProfitPrimed && priceData.isProfit ? ' primed-glow' : ''
    if (!showFeeBand) {
      // Fire active over a measurable fee band: keep the amber fee stretch
      // as a DOM element (same span as the classic fee leg — the canvas
      // starts at breakeven so it paints only the earned part above it).
      // The loss side falls through to today's single fill, unchanged.
      if (fxActive && feeBandActive) {
        const be = priceData.breakevenPosition as number
        if (!isShortBand && priceData.currentPosition > priceData.entryPosition) {
          return [{
            key: 'fill-fee',
            className: `${base} bg-amber-500`,
            style: segStyle(priceData.entryPosition, Math.min(priceData.currentPosition, be)),
            title: feeZoneTitle,
          }]
        }
        if (isShortBand && priceData.currentPosition < priceData.entryPosition) {
          return [{
            key: 'fill-fee',
            className: `${base} bg-amber-500`,
            style: segStyle(Math.max(priceData.currentPosition, be), priceData.entryPosition),
            title: feeZoneTitle,
          }]
        }
      }
      return [{
        key: 'fill',
        className: `${base} ${fxActive ? 'bg-transparent' : priceData.isProfit ? 'bg-green-500' : 'bg-red-500'}${glowClass}`,
        style: segStyle(priceData.fillStart, priceData.fillStart + priceData.fillWidth),
      }]
    }
    const be = priceData.breakevenPosition as number
    if (!isShortBand) {
      if (priceData.currentPosition <= priceData.entryPosition) {
        return [{
          key: 'fill-loss',
          className: `${base} bg-red-500${glowClass}`,
          style: segStyle(priceData.currentPosition, priceData.entryPosition),
        }]
      }
      const segs: { key: string; className: string; style: { left: string; width: string }; title?: string }[] = [{
        key: 'fill-fee',
        className: `${base} bg-amber-500`,
        style: segStyle(priceData.entryPosition, Math.min(priceData.currentPosition, be)),
        title: feeZoneTitle,
      }]
      if (priceData.currentPosition > be) {
        segs.push({
          key: 'fill-profit',
          className: `${base} bg-green-500${glowClass}`,
          style: segStyle(be, priceData.currentPosition),
        })
      }
      return segs
    }
    if (priceData.currentPosition >= priceData.entryPosition) {
      return [{
        key: 'fill-loss',
        className: `${base} bg-red-500${glowClass}`,
        style: segStyle(priceData.entryPosition, priceData.currentPosition),
      }]
    }      const segs: { key: string; className: string; style: { left: string; width: string }; title?: string }[] = [{
        key: 'fill-fee',
        className: `${base} bg-amber-500`,
        style: segStyle(Math.max(priceData.currentPosition, be), priceData.entryPosition),
        title: feeZoneTitle,
      }]
    if (priceData.currentPosition < be) {
      segs.push({
        key: 'fill-profit',
        className: `${base} bg-green-500${glowClass}`,
        style: segStyle(priceData.currentPosition, be),
      })
    }
    return segs
  })()
  const headroom = fxIntensity ? fxHeadroom(fx, fxIntensity.loss) : { top: 24, bottom: 24 }
  // Labels sit in front of the canvas; the shadow keeps them legible over flames/ice.
  const labelShadow = fx.enabled ? { textShadow: '0 0 3px #0b1220, 0 0 3px #0b1220' } : {}
  const currentTier = tierClasses(tiers.current, currentPos)
  const targetTier = tierClasses(tiers.target, targetPos)
  // Edge labels hang off their tick's inner side so the text never bleeds
  // outside the card; the ticks stay at the true price positions.
  const buyLabelShift = priceBarLabelShift(clampPct(priceData.entryPosition))
  const currentLabelShift = priceBarLabelShift(clampPct(priceData.currentPosition))
  const targetLabelShift = priceBarLabelShift(clampPct(priceData.targetPosition))

  return (
    <div>
      {priceData.hiddenDcaCount > 0 && (
        <div className="mb-1 flex items-center gap-1">
          <span
            className="text-[10px] text-slate-500"
            title={`${priceData.hiddenDcaCount} farther safety/grace order${priceData.hiddenDcaCount > 1 ? 's' : ''} hidden — set SO to All to show the full ladder`}
          >
            <span className="text-purple-400/80">+{priceData.hiddenDcaCount} more SO{priceData.hiddenDcaCount > 1 ? 's' : ''}</span>
          </span>
        </div>
      )}
      {/* Price Bar */}
      <div
        className={fxActive ? 'relative w-full' : 'relative w-full pt-6 pb-6'}
        style={fxActive ? { paddingTop: headroom.top, paddingBottom: headroom.bottom } : undefined}
      >
        <div className="relative w-full h-2 bg-slate-700 rounded-full">
          {/* Fill between entry and current. A measurable breakeven splits
              it (longs above entry, shorts mirrored below): amber across
              the fee-coverage zone (entry->breakeven), green only past
              breakeven; red on the loss side as today. Unmeasurable
              breakeven keeps the single fill exactly as before. */}
          {fillSegments.map((seg, i) => {
            const lastTitle = i === fillSegments.length - 1 ? primedTitle : undefined
            const title = seg.title && lastTitle ? `${seg.title} \u00b7 ${lastTitle}` : seg.title ?? lastTitle
            return (
              <div
                key={seg.key}
                className={seg.className}
                title={title}
                style={seg.style}
              />
            )
          })}

          {fxActive && fxIntensity && (() => {
            // The canvas paints the EARNED fill: rebased to start at
            // breakeven so the fee zone stays bare track under fx too.
            const span = fxFillSpan({
              entryPosition: priceData.entryPosition,
              currentPosition: priceData.currentPosition,
              breakevenPosition: priceData.breakevenPosition,
              direction: priceData.direction,
            })
            return (
            <PriceBarFx
              fillStartPct={Math.max(0, Math.min(100, span.start))}
              fillWidthPct={Math.max(0, Math.min(100 - span.start, span.width))}
              intensity={fxIntensity}
              fx={fx}
              seed={seedFromId(position.id)}
            />
            )
          })()}

          {/* Buy Price */}
          <div
            className="absolute z-10 flex flex-col items-center pointer-events-none"
            style={{
              ...labelShadow,
              left: `${Math.max(0, Math.min(100, priceData.entryPosition))}%`,
              transform: 'translateX(-50%)',
              ...(buyPos === 'top' ? { bottom: '100%' } : { top: '100%' })
            }}
          >
            <div ref={buyLabelRef} style={{ transform: buyLabelShift }} className={`text-[9px] text-slate-400 whitespace-nowrap ${buyPos === 'top' ? 'mb-0.5' : 'mt-0.5'}`}>
              Buy {formatPrice(priceData.entryPrice, position.product_id || 'ETH-BTC')}
            </div>
            {buyPos === 'top' && <div className="w-px h-3 bg-slate-400" />}
          </div>

          {/* Current Price */}
          <div
            className="absolute z-10 flex flex-col items-center pointer-events-none"
            style={{
              ...labelShadow,
              left: `${Math.max(0, Math.min(100, priceData.currentPosition))}%`,
              transform: 'translateX(-50%)',
              ...(currentPos === 'top' ? { bottom: '100%' } : { top: '100%' })
            }}
          >
            {currentPos === 'bottom' && <div className={`w-px ${currentTier.tick} ${currentTickColor}`} />}
            <div ref={currentLabelRef} style={{ transform: currentLabelShift }} className={`text-[9px] whitespace-nowrap font-semibold ${currentLabelColor} ${currentTier.margin}`}>
              {pnl.percent >= 0 ? '+' : ''}{pnl.percent.toFixed(2)}% {formatPrice(priceData.currentPriceValue, position.product_id || 'ETH-BTC')}
            </div>
            {currentPos === 'top' && <div className={`w-px ${currentTier.tick} ${currentTickColor}`} />}
          </div>

          {/* Target Price (MP) */}
          <div
            className="absolute z-10 flex flex-col items-center pointer-events-none"
            style={{
              ...labelShadow,
              left: `${Math.max(0, Math.min(100, priceData.targetPosition))}%`,
              transform: 'translateX(-50%)',
              ...(targetPos === 'top' ? { bottom: '100%' } : { top: '100%' })
            }}
          >
            {targetPos === 'bottom' && <div className={`w-px ${targetTier.tick} bg-emerald-400`} />}
            <div ref={targetLabelRef} style={{ transform: targetLabelShift }} className={`text-[9px] text-emerald-400 whitespace-nowrap ${targetTier.margin}`}>
              MP {formatPrice(priceData.targetPrice, position.product_id || 'ETH-BTC')}
            </div>
            {targetPos === 'top' && <div className={`w-px ${targetTier.tick} bg-emerald-400`} />}
          </div>

          {/* Break-even tick: marks exactly where green starts, drawn in the
              SO tick pattern below the bar. No pointer-events-none: the tick
              carries the fee-adjusted breakeven tooltip. The label yields
              (hides, tick stays) when a below-row neighbor crowds it. */}
          {priceData.breakevenPosition != null && priceData.breakevenPrice != null && (() => {
            // Wide bottom-row labels (current/target) bury the BE text inside
            // BE_LABEL_GAP; Buy always renders up top. The tiny
            // two-row-staggered SO ticks only ever graze it (BE_SO_GAP).
            const beNeighbors: number[] = []
            if (priceData.currentPos === 'bottom') beNeighbors.push(priceData.currentPosition)
            if (priceData.targetPos === 'bottom') beNeighbors.push(priceData.targetPosition)
            const beSoNeighbors = priceData.dcaPrices.map(
              (dca) => ((dca.price - priceData.minPrice) / priceData.priceRange) * 100,
            )
            const hideBeLabel = beLabelHidden(
              priceData.breakevenPosition as number,
              beNeighbors,
            ) || beLabelHidden(
              priceData.breakevenPosition as number,
              beSoNeighbors,
              BE_SO_GAP,
            )
            const bePrice = priceData.breakevenPrice as number
            return (
              <div
                className="absolute z-10 flex flex-col items-center"
                style={{
                  ...labelShadow,
                  left: `${Math.max(0, Math.min(100, priceData.breakevenPosition as number))}%`,
                  transform: 'translateX(-50%)',
                  top: '100%',
                }}
                title={`Break-even after fees: ${formatPrice(bePrice, position.product_id || 'ETH-BTC')}`}
              >
                <div className="w-px h-2 bg-amber-500" />
                {!hideBeLabel && (
                  <div
                    className="text-[8px] text-amber-500 whitespace-nowrap mt-0.5"
                    style={{ transform: priceBarLabelShift(clampPct(priceData.breakevenPosition as number)) }}
                  >
                    BE {formatPrice(bePrice, position.product_id || 'ETH-BTC')}
                  </div>
                )}
              </div>
            )
          })()}

          {/* DCA Level Tick Marks - show all remaining DCA targets */}
          {priceData.dcaPrices.map((dca, idx) => {
            const dcaBarPosition = ((dca.price - priceData.minPrice) / priceData.priceRange) * 100
            // Grace SOs (level beyond the configured max) render in amber with a
            // "G" label, matching the deal chart, so non-standard levels stand out.
            const isGrace = dca.level > priceData.configuredMaxDCA
            const tickColor = isGrace ? 'bg-amber-500' : 'bg-purple-400'
            const textColor = isGrace ? 'text-amber-500' : 'text-purple-400'
            const label = isGrace ? `G${dca.level - priceData.configuredMaxDCA}` : `SO${dca.level}`
            // Show every SO label; stagger adjacent ones onto two rows so they don't
            // overlap (the old "first + last only when >3" rule hid every middle label
            // once a deal had 4+ safety orders).
            return (
              <div
                key={`dca-${dca.level}`}
                className="absolute z-10 flex flex-col items-center pointer-events-none"
                style={{
                  ...labelShadow,
                  left: `${Math.max(0, Math.min(100, dcaBarPosition))}%`,
                  transform: 'translateX(-50%)',
                  top: '100%'
                }}
              >
                <div className={`w-px ${idx === 0 ? 'h-3' : 'h-2'} ${tickColor}`} />
                <div
                  className={`text-[8px] ${textColor} whitespace-nowrap ${idx % 2 === 0 ? 'mt-0.5' : 'mt-3'}`}
                  style={{ transform: priceBarLabelShift(clampPct(dcaBarPosition)) }}
                >
                  {label}
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
})

PriceBar.displayName = 'PriceBar'
