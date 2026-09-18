import { useState, useCallback, useRef, useEffect, useMemo } from 'react'
import { botValidationApi } from '../../services/api'
import type { StrategyConfig } from '../../types'
import AdvancedConditionBuilder from './AdvancedConditionBuilder'
import { EXCHANGE_MINIMUMS, calculateSoftCeiling, getConfiguredMaxConcurrentDeals } from '../bots'
import {
  numericProps,
  safeParseFloat,
  calculateDCABudget,
  toConditionExpression,
  hasBullFlagEntry,
} from './DCABudgetConfigForm.helpers'

interface DCABudgetConfigFormProps {
  config: StrategyConfig
  onChange: (config: StrategyConfig) => void
  quoteCurrency?: string  // 'BTC', 'USD', 'USDC', etc. - defaults to 'BTC'
  aggregateBtcValue?: number  // Total BTC value for min percentage calculation
  aggregateUsdValue?: number  // Total USD value for min percentage calculation
  aggregateEthValue?: number  // Total ETH value for min percentage calculation
  aggregateQuoteValue?: number // Total selected quote-bucket value for min percentage calculation
  // Bot-level budget fields for DCA calculator
  budgetPercentage?: number  // Bot's budget as % of total portfolio
  productIds?: string[]  // Selected trading pair IDs — used to fetch worst-case exchange minimum
  numPairs?: number  // Number of trading pairs
  splitBudget?: boolean  // Whether to split budget across pairs
  maxConcurrentDeals?: number  // Max number of simultaneous positions
  effectiveMaxDeals?: number // Sensible maximum for deals
  // Backend's authoritative soft-ceiling for the saved config (Bot.soft_ceiling_effective_max).
  // Used as the display fallback when the live client estimate isn't computable yet,
  // so the modal can't disagree with the bots-page badge / trading engine.
  backendEffectiveCeiling?: number | null
}

function DCABudgetConfigForm({
  config,
  onChange,
  quoteCurrency = 'BTC',
  aggregateBtcValue,
  aggregateUsdValue,
  aggregateEthValue,
  aggregateQuoteValue,
  budgetPercentage,
  productIds,
  numPairs: _numPairs,
  splitBudget: _splitBudget,
  maxConcurrentDeals,
  effectiveMaxDeals,
  backendEffectiveCeiling
}: DCABudgetConfigFormProps) {
  // Track which fields have validation error (red flash)
  const [errorFields, setErrorFields] = useState<Set<string>>(new Set())
  const errorTimeoutRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({})
  // Start from the known exchange floor for this quote currency so the soft-ceiling
  // preview is immediately computable; the async fetch below refines it with the
  // real worst-case minimum for the selected pairs.
  const fallbackWorstCaseMin = quoteCurrency === 'BTC' ? 0.0001 : quoteCurrency === 'ETH' ? 0.001 : 1.0
  const [worstCaseMin, setWorstCaseMin] = useState<number>(fallbackWorstCaseMin)

  // Stable key for the selected product list — avoids re-fetching on every render
  // when the parent creates a new array reference with the same contents.
  const productIdsKey = useMemo(
    () => (productIds || []).join(','),
    [productIds]
  )

  // Fetch worst-case minimum order size from the exchange for selected pairs.
  // This refines the immediate fallback estimate used above.
  useEffect(() => {
    // Immediately reflect the selected quote currency's floor (so switching
    // BTC<->USD doesn't briefly show the old currency's minimum); the fetch
    // below refines it for the selected pairs.
    setWorstCaseMin(fallbackWorstCaseMin)
    if (!productIdsKey) return

    const fetchMin = async () => {
      try {
        const result = await botValidationApi.getWorstCaseMinimum(
          productIdsKey.split(',')
        )
        setWorstCaseMin(result.max_min_quote)
      } catch (err) {
        console.error('Failed to fetch worst case min:', err)
        // Keep/restore the known exchange floor value on error
        setWorstCaseMin(fallbackWorstCaseMin)
      }
    }
    fetchMin()
  }, [productIdsKey, quoteCurrency, fallbackWorstCaseMin])

  // Clean up timeouts on unmount
  useEffect(() => {
    const timeouts = errorTimeoutRef.current
    return () => {
      Object.values(timeouts).forEach(clearTimeout)
    }
  }, [])

  const updateConfig = useCallback((key: string, value: unknown) => {
    onChange({ ...config, [key]: value })
  }, [config, onChange])

  // Determine if this is a fiat (USD-based) or crypto (BTC-based) bot
  const isFiatQuote = ['USD', 'USDC', 'USDT', 'EUR'].includes(quoteCurrency)

  // Get the aggregate value for the quote currency
  const aggregateValue =
    aggregateQuoteValue ??
    (quoteCurrency === 'ETH'
      ? aggregateEthValue
      : isFiatQuote
      ? aggregateUsdValue
      : aggregateBtcValue)

  // Live client estimate using the SAME shared helper as the bots-page badge,
  // so the two can't diverge. Returns null when not yet computable (e.g. the
  // worst-case minimum hasn't loaded) — in that case fall back to the backend's
  // authoritative ceiling rather than guessing, and only then to the raw max.
  const localCeiling = calculateSoftCeiling(
    config, aggregateValue || 0, budgetPercentage || 0, worstCaseMin, maxConcurrentDeals || 1000
  )
  // The backend's stored ceiling is authoritative — prefer it over the live
  // client estimate so the edit modal and the bots-page badge can't disagree.
  // The live estimate is only a preview/fallback when no backend value exists
  // yet (e.g. a brand-new bot before its first monitor cycle).
  const displayCeiling = backendEffectiveCeiling ?? localCeiling ?? null
  // The budget breakdown math always needs a concrete deal count.
  const effectiveDealsForMath = displayCeiling ?? (maxConcurrentDeals || 1)
  // The "effective maximum" is the number of selected eligible coins; it is used
  // as the hard cap for the Max Concurrent Deals input so users can't save a
  // value larger than the available slots.
  // const hardMaxDeals = effectiveMaxDeals || 1

  // Check if budget calculator is active
  // Only auto-calculate when user has enabled the toggle AND has a budget set
  const useBudgetCalculator = config.auto_calculate_order_sizes === true &&
                                !!(aggregateValue && budgetPercentage && budgetPercentage > 0)

  // Get exchange minimum for this quote currency
  const exchangeMinimum = EXCHANGE_MINIMUMS[quoteCurrency as keyof typeof EXCHANGE_MINIMUMS] || 0.0001

  // Auto-calculate order sizes when budget calculator is active
  useEffect(() => {
    if (useBudgetCalculator && (config.max_safety_orders ?? 5) > 0) {
      // Size against the soft-ceiling-EFFECTIVE deal count (what the engine
      // actually runs), not the raw configured max. Otherwise, when the ceiling
      // cuts e.g. 20 deals to 5, the auto-written base order is sized for 20
      // (≈4x too small). effectiveDealsForMath already falls back to the raw max
      // when no ceiling is active.
      const breakdown = calculateDCABudget(
        aggregateValue!,
        budgetPercentage!,
        effectiveDealsForMath,
        config.max_safety_orders ?? 5,
        config.safety_order_volume_scale ?? 1.0,
        exchangeMinimum
      )

      // Only update if values have changed to avoid infinite loop
      const baseOrderKey = 'base_order_size'
      const safetyOrderKey = 'safety_order_size'

      if (config[baseOrderKey] !== breakdown.baseOrderSize ||
          config[safetyOrderKey] !== breakdown.safetyOrders[0]?.size) {
        onChange({
          ...config,
          [baseOrderKey]: breakdown.baseOrderSize,
          [safetyOrderKey]: breakdown.safetyOrders[0]?.size || breakdown.baseOrderSize,
          base_order_type: 'fixed'  // Force to fixed when using calculator
        })
      }
    }
    // This effect WRITES config (via onChange) when the budget calculator is on.
    // It must key only on the budget inputs, not on `config`/`onChange` — depending
    // on the config it produces would re-trigger itself in an infinite loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [useBudgetCalculator, budgetPercentage, maxConcurrentDeals, effectiveDealsForMath,
      config.max_safety_orders, config.safety_order_volume_scale,
      aggregateValue, exchangeMinimum])

  // Calculate minimum percentage needed to meet exchange minimum
  const calculateMinPercentage = useCallback(() => {
    if (!aggregateValue || aggregateValue <= 0) return 1 // Default 1% if no balance info
    const minPct = (exchangeMinimum / aggregateValue) * 100
    // Round up to nearest 0.1%
    return Math.ceil(minPct * 10) / 10
  }, [aggregateValue, exchangeMinimum])

  // Flash error and auto-correct percentage field
  const validateAndCorrectPercentage = useCallback((fieldKey: string, currentValue: number, minValue: number) => {
    if (currentValue < minValue) {
      // Add error state (red flash)
      setErrorFields(prev => new Set(prev).add(fieldKey))

      // Clear any existing timeout for this field
      if (errorTimeoutRef.current[fieldKey]) {
        clearTimeout(errorTimeoutRef.current[fieldKey])
      }

      // After 1 second, remove error state and auto-correct to minimum
      errorTimeoutRef.current[fieldKey] = setTimeout(() => {
        setErrorFields(prev => {
          const next = new Set(prev)
          next.delete(fieldKey)
          return next
        })
        updateConfig(fieldKey, minValue)
      }, 1000)
    }
  }, [updateConfig])

  // Calculate minimum safety order percentage (as % of base order)
  // Safety order = base_order_size * (safety_order_percentage / 100)
  // For SO to meet minimum: base_order_size * (so_pct / 100) >= exchangeMinimum
  // so_pct >= (exchangeMinimum / base_order_size) * 100
  const calculateMinSafetyOrderPercentage = useCallback(() => {
    // Get actual base order size (not percentage)
    let baseSize: number

    if (config.base_order_type === 'fixed') {
      // Inlined getBaseOrderSize() to keep this memo's deps explicit (the helper
      // is defined below and also used in the form inputs).
      baseSize = config.base_order_size !== undefined
        ? config.base_order_size
        : config.base_order_btc !== undefined
          ? config.base_order_btc
          : (isFiatQuote ? 10 : 0.001)
    } else {
      // Calculate from percentage
      if (!aggregateValue || aggregateValue <= 0) return 10
      baseSize = (aggregateValue * (config.base_order_percentage || 10)) / 100
    }

    if (baseSize <= 0) return 100 // Default if invalid base size

    // Calculate min SO percentage
    const minSoPct = (exchangeMinimum / baseSize) * 100
    // Round up to nearest 1%
    return Math.max(10, Math.ceil(minSoPct))
  }, [aggregateValue, exchangeMinimum, config.base_order_percentage, config.base_order_type, config.base_order_size, config.base_order_btc, isFiatQuote])

  // Use generic key names that work for both BTC and USD
  // Backend will store as base_order_size/safety_order_size with quote_currency
  const baseOrderKey = 'base_order_size'
  const safetyOrderKey = 'safety_order_size'

  // For backward compatibility, read from legacy keys if new ones not set
  const getBaseOrderSize = () => {
    if (config.base_order_size !== undefined) return config.base_order_size
    if (config.base_order_btc !== undefined) return config.base_order_btc
    return isFiatQuote ? 10 : 0.001  // Default: $10 for USD, 0.001 for BTC
  }

  const getSafetyOrderSize = () => {
    if (config.safety_order_size !== undefined) return config.safety_order_size
    if (config.safety_order_btc !== undefined) return config.safety_order_btc
    return isFiatQuote ? 5 : 0.0005  // Default: $5 for USD, 0.0005 for BTC
  }

  // Convert conditions to ConditionExpression format (handles legacy flat arrays)
  const baseOrderExpression = toConditionExpression(
    config.base_order_conditions,
    config.base_order_logic || 'and'
  )
  const safetyOrderExpression = toConditionExpression(
    config.safety_order_conditions,
    config.safety_order_logic || 'and'
  )
  const takeProfitExpression = toConditionExpression(
    config.take_profit_conditions,
    config.take_profit_logic || 'and'
  )

  // Bull flag entry uses pattern-calculated TSL/TTP, not percentage-based config
  const isPatternBasedEntry = hasBullFlagEntry(baseOrderExpression)

  return (
    <div className="space-y-6">
      {/* Deal Management Settings */}
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <h3 className="text-lg font-semibold text-white mb-4">Deal Management</h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Max Concurrent Deals
            </label>
            <input
              type="number"
              {...numericProps(
                getConfiguredMaxConcurrentDeals(config),
                1,
                (v) => {
                  // The configured max is authoritative — the engine naturally
                  // fills only what pairs, repeats, and budget allow. Never
                  // clamp here: same-coin repeats and later category changes
                  // make a max above today's eligible pair count legitimate.
                  // Normalize: write to the canonical key and drop the legacy
                  // key so the saved config has a single source of truth.
                  const { max_concurrent_positions: _, ...rest } = config
                  onChange({ ...rest, max_concurrent_deals: v === '' ? 1 : v })
                },
                true,
              )}
              min="1"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              Maximum positions that can be open at the same time
            </p>
            {typeof effectiveMaxDeals === 'number' &&
              getConfiguredMaxConcurrentDeals(config) > effectiveMaxDeals && (
                <p className="text-xs text-amber-400 mt-1">
                  Only {effectiveMaxDeals} pairs are eligible in this market —
                  deals beyond that fill only via same-coin repeats.
                </p>
              )}
          </div>

          <div className="md:col-span-2">
            <label className="flex items-center gap-2 text-sm font-medium text-slate-300 cursor-pointer group">
              <input
                type="checkbox"
                checked={config.enable_soft_ceiling || false}
                onChange={(e) => updateConfig('enable_soft_ceiling', e.target.checked)}
                className="rounded border-slate-600 bg-slate-700 text-blue-500"
              />
              <span className="group-hover:text-white transition-colors">
                Enable Deal Count Soft Ceiling
              </span>
            </label>
            <p className="text-xs text-slate-400 mt-1 ml-6">
              Dynamically limit concurrent deals based on your current budget to ensure every deal can meet exchange minimums.
              {config.enable_soft_ceiling && (
                <span className="block mt-1 text-blue-400 font-medium">
                  Current effective ceiling: {displayCeiling ?? 'calculating…'}
                  {displayCeiling != null && displayCeiling < (maxConcurrentDeals || 1)
                    ? ` (clamped from ${maxConcurrentDeals})`
                    : ''}
                </span>
              )}
            </p>
          </div>

          {/* Min 24h Volume Filter */}
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Min 24h Volume ({isFiatQuote ? quoteCurrency : 'BTC'})
            </label>
            <input
              type="number"
              {...numericProps(config.min_daily_volume, 0, v => updateConfig('min_daily_volume', v))}
              min="0"
              step={isFiatQuote ? 1000 : 0.1}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              {config.min_daily_volume && config.min_daily_volume > 0
                ? `Skip pairs with less than ${config.min_daily_volume} ${isFiatQuote ? quoteCurrency : 'BTC'} daily volume`
                : 'No volume filter (0 = disabled)'}
            </p>
          </div>

          {/* Max Simultaneous Same Pair */}
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1 flex items-center gap-1">
              Max Simultaneous Deals (Same Pair)
              <span className="text-slate-400 text-xs ml-1">
                (1 - {config.max_concurrent_deals || 1})
              </span>
              <span
                className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-slate-600 text-slate-300 text-xs cursor-help"
                title="Controls how many positions can be open on the SAME trading pair simultaneously. A new deal for the same pair only opens after ALL existing deals on that pair have exhausted their safety orders."
              >i</span>
            </label>
            <input
              type="number"
              {...numericProps(config.max_simultaneous_same_pair, 1, v => {
                const maxDeals = config.max_concurrent_deals || 1
                updateConfig('max_simultaneous_same_pair', typeof v === 'number' ? Math.min(v, maxDeals) : v)
              }, true)}
              min="1"
              max={config.max_concurrent_deals || 1}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              New deals for the same pair open only after all existing deals have exhausted their safety orders
            </p>
          </div>
        </div>
      </div>

      {/* Base Order Settings */}
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-semibold text-white">Base Order</h3>
          {budgetPercentage && budgetPercentage > 0 && aggregateValue && (
            <label className="flex items-center gap-2 cursor-pointer">
              <span className="text-sm text-slate-400">
                {config.auto_calculate_order_sizes ? 'Auto-calculated' : 'Manual'}
              </span>
              <div className="relative">
                <input
                  type="checkbox"
                  checked={config.auto_calculate_order_sizes || false}
                  onChange={(e) => {
                    // Toggle auto-calculation without changing the order type
                    // The system will auto-calculate percentages or fixed amounts
                    // based on the user's chosen order type
                    onChange({
                      ...config,
                      auto_calculate_order_sizes: e.target.checked
                    })
                  }}
                  className="sr-only peer"
                />
                <div className="w-11 h-6 bg-slate-600 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-emerald-500"></div>
              </div>
            </label>
          )}
        </div>
        {budgetPercentage && budgetPercentage > 0 && aggregateValue && (
          <p className="text-xs text-slate-400 mb-4">
            {config.auto_calculate_order_sizes
              ? '📊 Order sizes are automatically calculated from your budget allocation. Disable to manually specify order sizes.'
              : '✏️ Manually specify your order sizes below. Enable auto-calculate to have them computed from your budget.'}
          </p>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Base Order Type
              {useBudgetCalculator && (
                <span className="text-xs text-slate-400 ml-2">(Auto: Fixed)</span>
              )}
            </label>
            <select
              value={config.base_order_type || 'percentage'}
              onChange={(e) => updateConfig('base_order_type', e.target.value)}
              disabled={useBudgetCalculator}
              className={`w-full px-3 py-2 rounded border ${
                useBudgetCalculator
                  ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                  : 'bg-slate-700 text-white border-slate-600'
              }`}
            >
              <option value="percentage">% of {quoteCurrency} Balance</option>
              <option value="fixed">Fixed {quoteCurrency} Amount</option>
            </select>
          </div>

          {config.base_order_type === 'percentage' ? (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Base Order % of {quoteCurrency} Balance
                {aggregateValue && !useBudgetCalculator && (
                  <span className="text-xs text-slate-400 ml-2">
                    (min: {calculateMinPercentage().toFixed(1)}%)
                  </span>
                )}
              </label>
              <input
                type="number"
                value={(config.base_order_percentage as number | '') === '' || config.base_order_percentage == null ? '' : config.base_order_percentage}
                onChange={(e) => {
                  if (e.target.value === '') { updateConfig('base_order_percentage', ''); return }
                  const v = safeParseFloat(e.target.value)
                  if (v !== undefined) updateConfig('base_order_percentage', v)
                }}
                onBlur={(e) => {
                  const v = safeParseFloat(e.target.value)
                  const finalV = v !== undefined ? v : 10
                  updateConfig('base_order_percentage', finalV)
                  validateAndCorrectPercentage('base_order_percentage', finalV, calculateMinPercentage())
                }}
                readOnly={useBudgetCalculator}
                min={calculateMinPercentage()}
                max="100"
                step="0.01"
                className={`w-full px-3 py-2 rounded border transition-colors duration-200 ${
                  useBudgetCalculator
                    ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                    : errorFields.has('base_order_percentage')
                    ? 'border-red-500 bg-red-900/30 bg-slate-700 text-white'
                    : 'bg-slate-700 text-white border-slate-600'
                }`}
                title={useBudgetCalculator ? 'Automatically calculated from budget settings' : ''}
              />
              {errorFields.has('base_order_percentage') && !useBudgetCalculator && (
                <p className="text-xs text-red-400 mt-1">
                  Below exchange minimum. Adjusting to {calculateMinPercentage().toFixed(1)}%...
                </p>
              )}
            </div>
          ) : (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Base Order {quoteCurrency} Amount
                {useBudgetCalculator && (
                  <span className="text-xs text-emerald-400 ml-2">
                    (Auto-calculated from budget)
                  </span>
                )}
              </label>
              <input
                type="number"
                value={(getBaseOrderSize() as number | '') === '' || getBaseOrderSize() == null ? '' : getBaseOrderSize()}
                onChange={(e) => {
                  if (e.target.value === '') {
                    updateConfig(baseOrderKey, '')
                    updateConfig('quote_currency', quoteCurrency)
                    return
                  }
                  const v = safeParseFloat(e.target.value)
                  if (v !== undefined) {
                    // Store both for backward compatibility and update quote_currency
                    updateConfig(baseOrderKey, v)
                    updateConfig('quote_currency', quoteCurrency)
                  }
                }}
                onBlur={(e) => {
                  const v = safeParseFloat(e.target.value)
                  updateConfig(baseOrderKey, v !== undefined ? v : (isFiatQuote ? 10 : 0.001))
                  updateConfig('quote_currency', quoteCurrency)
                }}
                readOnly={useBudgetCalculator}
                min={isFiatQuote ? 1 : 0.0001}
                max={isFiatQuote ? 100000 : 10}
                step={isFiatQuote ? 1 : 0.00000001}
                className={`w-full px-3 py-2 rounded border ${
                  useBudgetCalculator
                    ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                    : 'bg-slate-700 text-white border-slate-600'
                }`}
                title={useBudgetCalculator ? 'Automatically calculated from budget settings' : ''}
              />
            </div>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Base Order Execution
            </label>
            <select
              value={config.base_execution_type || 'market'}
              onChange={(e) => updateConfig('base_execution_type', e.target.value)}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            >
              <option value="market">Market (instant fill)</option>
              <option value="limit">Limit (at current price)</option>
              <option value="post_only_limit">Post-Only Limit (maker ~0.60%, joins the bid)</option>
            </select>
          </div>
        </div>

        {/* Base Order Entry Conditions */}
        <AdvancedConditionBuilder
          title="Base Order Entry Conditions"
          description="When to open a new position (base order). Use groups for complex logic like (A AND B) OR (C AND D)."
          expression={baseOrderExpression}
          onChange={(expression) => updateConfig('base_order_conditions', expression)}
        />
      </div>

      {/* Pattern-Based Entry Info (Bull Flag) */}
      {isPatternBasedEntry && (
        <div className="bg-emerald-900/30 rounded-lg p-4 border border-emerald-700">
          <h3 className="text-lg font-semibold text-emerald-400 mb-2">Pattern-Based Exit Strategy</h3>
          <p className="text-sm text-emerald-300/80">
            Bull Flag entry uses <strong>pattern-calculated targets</strong> instead of percentage-based settings:
          </p>
          <ul className="text-sm text-emerald-300/80 mt-2 ml-4 list-disc space-y-1">
            <li><strong>Stop Loss</strong>: Trailing stop at pullback low (moves up as price rises)</li>
            <li><strong>Take Profit</strong>: Trailing TP at 2x risk (activates when target reached, then trails 1%)</li>
            <li><strong>No DCA</strong>: Bull flag is a momentum trade - uses TSL/TTP exit strategy</li>
          </ul>
        </div>
      )}

      {/* Safety Order Settings - hidden for pattern-based entries */}
      {!isPatternBasedEntry && (
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-semibold text-white">Safety Orders (DCA)</h3>
          <label className="flex items-center gap-2 cursor-pointer">
            <span className="text-sm text-slate-400">
              {(config.max_safety_orders ?? 5) > 0 ? 'Enabled' : 'Disabled'}
            </span>
            <div className="relative">
              <input
                type="checkbox"
                checked={(config.max_safety_orders ?? 5) > 0}
                onChange={(e) => {
                  if (e.target.checked) {
                    updateConfig('max_safety_orders', 5)
                  } else {
                    updateConfig('max_safety_orders', 0)
                  }
                }}
                className="sr-only peer"
              />
              <div className="w-11 h-6 bg-slate-600 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-emerald-500"></div>
            </div>
          </label>
        </div>

        {(config.max_safety_orders ?? 5) > 0 && (
          <>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Max Safety Orders
            </label>
            <input
              type="number"
              {...numericProps(config.max_safety_orders, 5, v => updateConfig('max_safety_orders', v), true)}
              min="1"
              max="100"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
          </div>

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Grace Safety Orders
            </label>
            <input
              type="number"
              {...numericProps(config.grace_safety_orders, 0, v => updateConfig('grace_safety_orders', v), true)}
              min="0"
              max="100"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              Bonus safety orders beyond Max, used only after the configured ones are spent.
              Excluded from your budget &mdash; they intentionally overallocate (accepted
              risk), expanding the deal&rsquo;s budget just-in-time like a manual bump.
              They appear in amber on the deal chart. 0 = off.
            </p>
          </div>

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Safety Order Type
              {useBudgetCalculator && (
                <span className="text-xs text-slate-400 ml-2">(Auto: Fixed)</span>
              )}
            </label>
            <select
              value={config.safety_order_type || 'percentage_of_base'}
              onChange={(e) => updateConfig('safety_order_type', e.target.value)}
              disabled={useBudgetCalculator}
              className={`w-full px-3 py-2 rounded border ${
                useBudgetCalculator
                  ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                  : 'bg-slate-700 text-white border-slate-600'
              }`}
            >
              <option value="percentage_of_base">% of Base Order</option>
              <option value="fixed">Fixed {quoteCurrency} Amount</option>
            </select>
          </div>

          {config.safety_order_type === 'percentage_of_base' ? (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Safety Order % of Base
                {aggregateValue && !useBudgetCalculator && (
                  <span className="text-xs text-slate-400 ml-2">
                    (min: {calculateMinSafetyOrderPercentage()}%)
                  </span>
                )}
              </label>
              <input
                type="number"
                value={(config.safety_order_percentage as number | '') === '' || config.safety_order_percentage == null ? '' : config.safety_order_percentage}
                onChange={(e) => {
                  if (e.target.value === '') { updateConfig('safety_order_percentage', ''); return }
                  const v = safeParseFloat(e.target.value)
                  if (v !== undefined) updateConfig('safety_order_percentage', v)
                }}
                onBlur={(e) => {
                  const v = safeParseFloat(e.target.value)
                  const finalV = v !== undefined ? v : 50
                  updateConfig('safety_order_percentage', finalV)
                  validateAndCorrectPercentage('safety_order_percentage', finalV, calculateMinSafetyOrderPercentage())
                }}
                readOnly={useBudgetCalculator}
                min={calculateMinSafetyOrderPercentage()}
                max="500"
                step="1"
                className={`w-full px-3 py-2 rounded border transition-colors duration-200 ${
                  useBudgetCalculator
                    ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                    : errorFields.has('safety_order_percentage')
                    ? 'border-red-500 bg-red-900/30 bg-slate-700 text-white'
                    : 'bg-slate-700 text-white border-slate-600'
                }`}
                title={useBudgetCalculator ? 'Automatically calculated from budget settings' : ''}
              />
              {errorFields.has('safety_order_percentage') && !useBudgetCalculator && (
                <p className="text-xs text-red-400 mt-1">
                  Below exchange minimum. Adjusting to {calculateMinSafetyOrderPercentage()}%...
                </p>
              )}
            </div>
          ) : (
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Safety Order {quoteCurrency} Amount
                {useBudgetCalculator && (
                  <span className="text-xs text-emerald-400 ml-2">
                    (Auto-calculated from budget)
                  </span>
                )}
              </label>
              <input
                type="number"
                value={(getSafetyOrderSize() as number | '') === '' || getSafetyOrderSize() == null ? '' : getSafetyOrderSize()}
                onChange={(e) => {
                  if (e.target.value === '') { updateConfig(safetyOrderKey, ''); return }
                  const v = safeParseFloat(e.target.value)
                  if (v !== undefined) updateConfig(safetyOrderKey, v)
                }}
                onBlur={(e) => {
                  const v = safeParseFloat(e.target.value)
                  updateConfig(safetyOrderKey, v !== undefined ? v : (isFiatQuote ? 5 : 0.0005))
                }}
                readOnly={useBudgetCalculator}
                min={isFiatQuote ? 1 : 0.0001}
                max={isFiatQuote ? 100000 : 10}
                step={isFiatQuote ? 1 : 0.00000001}
                className={`w-full px-3 py-2 rounded border ${
                  useBudgetCalculator
                    ? 'bg-slate-800 text-slate-400 border-slate-700 cursor-not-allowed'
                    : 'bg-slate-700 text-white border-slate-600'
                }`}
                title={useBudgetCalculator ? 'Automatically calculated from budget settings' : ''}
              />
            </div>
          )}

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Volatility Multiplier
            </label>
            <input
              type="number"
              {...numericProps(config.volatility_multiplier, 0.5, v => updateConfig('volatility_multiplier', v))}
              min="0"
              max="5"
              step="0.05"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              First SO = 14-day ATR% × this value (0.5 recommended). 0 = use Price Deviation % instead. Locked at base-order fill.
            </p>
          </div>

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Price Deviation %
            </label>
            <input
              type="number"
              {...numericProps(config.price_deviation, 2.0, v => updateConfig('price_deviation', v))}
              min="0.1"
              max="20"
              step="0.01"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              Fallback first-SO drop when Volatility Multiplier is 0 or daily ATR is unavailable
            </p>
          </div>

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              DCA Target Reference
            </label>
            <select
              value={config.dca_target_reference || 'average_price'}
              onChange={(e) => updateConfig('dca_target_reference', e.target.value)}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            >
              <option value="base_order">Base Order Price (first buy)</option>
              <option value="average_price">Average Entry Price</option>
              <option value="last_buy">Last Buy Price</option>
            </select>
            <p className="text-xs text-slate-400 mt-1">
              Calculate DCA deviation from this reference
            </p>
          </div>
        </div>

        {/* Safety Order Entry Conditions */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              DCA Order Execution
            </label>
            <select
              value={config.dca_execution_type || 'market'}
              onChange={(e) => updateConfig('dca_execution_type', e.target.value)}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            >
              <option value="market">Market (instant fill)</option>
              <option value="limit">Limit (at current price)</option>
              <option value="post_only_limit">Post-Only Limit (maker ~0.60%, joins the bid)</option>
            </select>
          </div>
        </div>

        <AdvancedConditionBuilder
          title="Safety Order Entry Conditions (Optional)"
          description="Additional conditions for DCA. Price target must ALWAYS be met first, then these conditions are checked."
          expression={safetyOrderExpression}
          onChange={(expression) => updateConfig('safety_order_conditions', expression)}
        />

        {/* Volume/Step Scaling - always visible */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-4 pt-4 border-t border-slate-600">
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Safety Order Volume Scale
              </label>
              <input
                type="number"
                {...numericProps(config.safety_order_volume_scale, 1.0, v => updateConfig('safety_order_volume_scale', v))}
                min="1.0"
                max="10.0"
                step="0.01"
                className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
              />
              <p className="text-xs text-slate-400 mt-1">1.0 = same size, 2.0 = double each time</p>
            </div>

            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Safety Order Step Scale
              </label>
              <input
                type="number"
                {...numericProps(config.safety_order_step_scale, 1.0, v => updateConfig('safety_order_step_scale', v))}
                min="1.0"
                max="10.0"
                step="0.01"
                className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
              />
              <p className="text-xs text-slate-400 mt-1">
                1.0 = even spacing, higher = exponential spacing
              </p>
            </div>
          </div>
          </>
        )}
      </div>
      )}

      {/* Take Profit Settings - hidden for pattern-based entries */}
      {!isPatternBasedEntry && (
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <h3 className="text-lg font-semibold text-white mb-4">Take Profit / Exit</h3>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Take Profit %
            </label>
            <input
              type="number"
              {...numericProps(config.take_profit_percentage, 3.0, v => updateConfig('take_profit_percentage', v))}
              min="0.1"
              max="50"
              step="0.01"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              {(config.take_profit_mode || 'fixed') === 'fixed' && 'Hard target — sell immediately when reached'}
              {(config.take_profit_mode || 'fixed') === 'trailing' && 'Activates trailing — then trails from peak'}
              {(config.take_profit_mode || 'fixed') === 'minimum' && 'Minimum profit floor for condition exits'}
            </p>
          </div>

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Take Profit Mode
            </label>
            <select
              value={config.take_profit_mode || 'fixed'}
              onChange={(e) => updateConfig('take_profit_mode', e.target.value)}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            >
              <option value="fixed">Fixed (sell at TP%)</option>
              <option value="trailing">Trailing (trail from peak after TP%)</option>
              <option value="minimum">Minimum (TP% is floor, conditions trigger exit)</option>
            </select>
          </div>

          {(config.take_profit_mode || 'fixed') === 'trailing' && (
          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Trailing Deviation %
            </label>
            <input
              type="number"
              {...numericProps(config.trailing_deviation, 1.0, v => updateConfig('trailing_deviation', v))}
              min="0.1"
              max="10"
              step="0.01"
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            />
            <p className="text-xs text-slate-400 mt-1">
              How far price can drop from peak before selling
            </p>
          </div>
          )}

          <div>
            <label className="block text-sm font-medium text-slate-300 mb-1">
              Exit Order Execution
            </label>
            <select
              value={config.take_profit_order_type || 'market'}
              onChange={(e) => updateConfig('take_profit_order_type', e.target.value)}
              className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
            >
              <option value="market">Market (instant fill)</option>
              <option value="limit">Limit (at mark price)</option>
              <option value="post_only_limit">Post-Only Limit (maker ~0.60%, joins the ask)</option>
            </select>
          </div>

          <div>
            <label className="flex items-center gap-2 text-sm font-medium text-slate-300 mb-1">
              <input
                type="checkbox"
                checked={config.stop_loss_enabled || false}
                onChange={(e) => updateConfig('stop_loss_enabled', e.target.checked)}
                className="rounded"
              />
              Enable Stop Loss
            </label>
            {config.stop_loss_enabled && (
              <div>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    {...numericProps(config.stop_loss_percentage, -10, v => updateConfig('stop_loss_percentage', v))}
                    min="-50"
                    max="-0.1"
                    step="0.01"
                    className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
                  />
                  <span className="text-slate-400 text-sm whitespace-nowrap">%</span>
                </div>
                <p className="text-xs text-slate-500 mt-1">
                  Sell if the deal drops this % below average buy price (e.g. -10 = sell at a 10% loss)
                </p>
              </div>
            )}
          </div>
        </div>

        {/* Take Profit Conditions - only visible in minimum mode */}
        {(config.take_profit_mode || 'fixed') === 'minimum' && (
        <>
          {(!config.take_profit_conditions ||
            (Array.isArray(config.take_profit_conditions) && config.take_profit_conditions.length === 0) ||
            (config.take_profit_conditions as { groups?: unknown[] })?.groups?.length === 0) && (
          <div className="bg-amber-900/30 border border-amber-700/50 rounded p-3 mb-4">
            <p className="text-xs text-amber-400">
              Minimum mode requires exit conditions. Without conditions, the bot will never sell via take profit.
            </p>
          </div>
          )}

          <AdvancedConditionBuilder
            title="Exit Conditions (Required)"
            description="Conditions that trigger sell when profit is above TP%. At least one condition required."
            expression={takeProfitExpression}
            onChange={(expression) => updateConfig('take_profit_conditions', expression)}
          />
        </>
        )}
      </div>
      )}

      {/* Slippage Guard */}
      <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
        <label className="flex items-center gap-2 text-lg font-semibold text-white mb-2 cursor-pointer">
          <input
            type="checkbox"
            checked={config.slippage_guard || false}
            onChange={(e) => updateConfig('slippage_guard', e.target.checked)}
            className="rounded"
          />
          Slippage Guard
        </label>
        <p className="text-xs text-slate-400 mb-4">
          Checks order book depth before market orders and blocks execution if estimated slippage exceeds
          the threshold. Skips silently when book data is unavailable (paper trading, API errors).
        </p>

        {config.slippage_guard && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Max Buy Slippage %
              </label>
              <input
                type="number"
                {...numericProps(config.max_buy_slippage_pct, 0.5, v => updateConfig('max_buy_slippage_pct', v))}
                min="0.01"
                max="5"
                step="0.01"
                className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
              />
              <p className="text-xs text-slate-400 mt-1">Max % above best ask price for buy orders</p>
            </div>
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">
                Max Sell Slippage %
              </label>
              <input
                type="number"
                {...numericProps(config.max_sell_slippage_pct, 0.5, v => updateConfig('max_sell_slippage_pct', v))}
                min="0.01"
                max="5"
                step="0.01"
                className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
              />
              <p className="text-xs text-slate-400 mt-1">
                Max % below best bid price.
                {(config.take_profit_mode || 'fixed') === 'minimum'
                  ? ' In Minimum TP mode, your TP% serves as the floor instead.'
                  : ''}
              </p>
            </div>
          </div>
        )}
      </div>

      {/* Summary */}
      <div className="bg-slate-900 rounded-lg p-4 border border-slate-700">
        <h4 className="text-sm font-semibold text-slate-300 mb-2">Strategy Summary</h4>
        <div className="text-xs text-slate-400 space-y-1">
          <p>
            🎯 <strong>Max Positions:</strong> {config.max_concurrent_deals || 1}
          </p>
          <p>
            📥 <strong>Base Order:</strong>{' '}
            {baseOrderExpression.groups.length > 0
              ? `${baseOrderExpression.groups.length} group(s), ${baseOrderExpression.groups.reduce((sum, g) => sum + g.conditions.length, 0)} condition(s)`
              : 'Manual start only'}
          </p>
          {isPatternBasedEntry ? (
            <>
              <p>
                🛡️ <strong>Stop Loss:</strong> Trailing (at pullback low)
              </p>
              <p>
                📤 <strong>Exit:</strong> Trailing TP (2x risk target, trails 1%)
              </p>
            </>
          ) : (
            <>
              <p>
                🔁 <strong>Safety Orders:</strong>{' '}
                {(config.max_safety_orders ?? 5) === 0
                  ? 'Disabled'
                  : safetyOrderExpression.groups.length > 0
                    ? `${safetyOrderExpression.groups.length} group(s), ${safetyOrderExpression.groups.reduce((sum, g) => sum + g.conditions.length, 0)} condition(s)`
                    : `Price deviation (${config.price_deviation || 2}%)`}
              </p>
              <p>
                📤 <strong>Exit:</strong> Take Profit {config.take_profit_percentage || 3}%
                {' '}({config.take_profit_mode || 'fixed'})
                {' '}via {config.take_profit_order_type || 'market'}
                {takeProfitExpression.groups.length > 0 &&
                  ` + ${takeProfitExpression.groups.length} group(s), ${takeProfitExpression.groups.reduce((sum, g) => sum + g.conditions.length, 0)} condition(s)`}
              </p>
            </>
          )}
        </div>

        {/* DCA Budget Breakdown - only show when auto-calculate is enabled */}
        {useBudgetCalculator && !isPatternBasedEntry && (config.max_safety_orders ?? 5) > 0 && (
          <div className="mt-4 pt-4 border-t border-slate-700">
            <h4 className="text-sm font-semibold text-slate-300 mb-2">💰 DCA Budget Calculator</h4>
            {(() => {
              const scEnabled = !!config.enable_soft_ceiling
              const effectiveDeals = scEnabled
                ? effectiveDealsForMath
                : maxConcurrentDeals || config.max_concurrent_deals || 1

              const breakdown = calculateDCABudget(
                aggregateValue,
                budgetPercentage,
                effectiveDeals,
                config.max_safety_orders ?? 5,
                config.safety_order_volume_scale ?? 1.0,
                exchangeMinimum
              )

              return (
                <div className="text-xs text-slate-400 space-y-1">
                  {breakdown.isOverAllocated && (
                    <div className="bg-yellow-900/30 border border-yellow-700 rounded p-2 mb-2">
                      <p className="text-yellow-400 font-semibold">⚠️ Over-Allocation Warning</p>
                      <p className="text-yellow-300 text-xs mt-1">
                        Order sizes enforced to exchange minimum ({exchangeMinimum.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}).
                        Each position needs {breakdown.totalCapitalPerDeal.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency},
                        but allocated budget per position is {breakdown.budgetPerDeal.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                        ({breakdown.budgetUtilization.toFixed(1)}% of budget).
                        Consider reducing max deals or safety orders.
                      </p>
                    </div>
                  )}
                  {breakdown.minimumEnforced && !breakdown.isOverAllocated && (
                    <div className="bg-blue-900/30 border border-blue-700 rounded p-2 mb-2">
                      <p className="text-blue-400 text-xs">
                        ℹ️ Some order sizes bumped to exchange minimum ({exchangeMinimum.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency})
                      </p>
                    </div>
                  )}
                  <p>
                    📊 <strong>Total Bot Budget:</strong> {breakdown.totalBudget.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                  </p>
                  <p>
                    🎯 <strong>Per Position:</strong> {breakdown.budgetPerDeal.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                    {' '}(divided by {effectiveDeals} max concurrent {effectiveDeals === 1 ? 'deal' : 'deals'})
                    {scEnabled && effectiveDeals < (maxConcurrentDeals || config.max_concurrent_deals || 1) && (
                      <span className="text-purple-400 ml-1">(Soft Ceiling active)</span>
                    )}
                  </p>
                  <p>
                    📥 <strong>Base Order:</strong> {breakdown.baseOrderSize.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                  </p>
                  {breakdown.safetyOrders.slice(0, 3).map((so) => (
                    <p key={so.order}>
                      🔁 <strong>SO{so.order}:</strong> {so.size.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency} (total: {so.total.toFixed(quoteCurrency === 'BTC' ? 8 : 2)})
                    </p>
                  ))}
                  {breakdown.safetyOrders.length > 3 && (
                    <p className="text-slate-500 italic">
                      ... {breakdown.safetyOrders.length - 3} more safety orders
                    </p>
                  )}
                  <p className="pt-2 border-t border-slate-700">
                    💵 <strong>Max Capital/Position:</strong> {breakdown.totalCapitalPerDeal.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                    {' '}({breakdown.budgetUtilization.toFixed(1)}% of per-position budget)
                  </p>
                  <p>
                    🔢 <strong>Max Simultaneous Capital:</strong> {breakdown.maxSimultaneousCapital.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency}
                    {' '}({effectiveDeals} positions × {breakdown.totalCapitalPerDeal.toFixed(quoteCurrency === 'BTC' ? 8 : 2)} {quoteCurrency})
                  </p>
                </div>
              )
            })()}
          </div>
        )}
      </div>
    </div>
  )
}

export default DCABudgetConfigForm
