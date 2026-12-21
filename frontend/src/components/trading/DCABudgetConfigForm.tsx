import { useState, useCallback, useRef, useEffect, useMemo } from 'react'
import { botValidationApi } from '../../services/api'
import type { SoConditionPreviewResponse, SoServerWarning } from '../../services/api/bots'
import type { StrategyConfig } from '../../types'
import type { Condition, ConditionExpression, Timeframe } from './AdvancedConditionBuilder'
import { EXCHANGE_MINIMUMS, calculateSoftCeiling, getConfiguredMaxConcurrentDeals } from '../bots'
import {
  numericProps,
  calculateDCABudget,
  toConditionExpression,
  hasBullFlagEntry,
  SO_OVERRIDES_KEY,
  GRACE_BUDGET_PCT_KEY,
  GRACE_BUDGET_BY_MARKET_KEY,
  deepCopyExpression,
  isExpressionEmpty,
  getSoOverrides,
  stripSoEditorKeys,
  parseGraceBudgetCap,
  type SoOverrideMode,
  type SafetyOrderOverride,
} from './DCABudgetConfigForm.helpers'
import { type SoDraftRow } from './DCASafetyOrderRows'
import BaseOrderSection from './DCABaseOrderSection'
import SafetyOrdersSection from './DCASafetyOrdersSection'
import TakeProfitSection from './DCATakeProfitSection'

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
  // Server validate-config warnings carrying an order number — surfaced per
  // per-order row by the parent (useValidation). Optional; empty by default.
  soServerWarnings?: SoServerWarning[]
}

// Seed one draft row per order. Existing overrides are kept; everything else
// is a deep copy of the global expression. Seeding never writes back into
// safety_order_conditions — only the overrides key is ever committed.
function seedSoDraftRows(
  cfg: StrategyConfig,
  globalExpr: ConditionExpression,
  maxSO: number,
  graceSO: number,
  fallbackMode: SoOverrideMode,
): SoDraftRow[] {
  const overrides = getSoOverrides(cfg)
  const rows: SoDraftRow[] = []
  for (let n = 1; n <= maxSO + graceSO; n++) {
    const existing = overrides.find(o => o.order_number === n)
    const isGrace = n > maxSO
    if (existing) {
      rows.push({
        order_number: n,
        mode: existing.mode,
        conditions: deepCopyExpression(existing.conditions),
        customized: true,
        isGrace,
      })
    } else {
      rows.push({
        order_number: n,
        mode: fallbackMode,
        conditions: deepCopyExpression(globalExpr),
        // Regular orders are the customized set by definition once ON;
        // grace orders start as pure global fallback until edited.
        customized: !isGrace,
        isGrace,
      })
    }
  }
  return rows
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
  backendEffectiveCeiling,
  soServerWarnings = []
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
        exchangeMinimum,
        config.safety_order_percentage ?? 50.0,
        config.safety_order_type ?? 'percentage_of_base'
      )

      // L2: no budget → no breakdown; never write fabricated sizes.
      if (!breakdown) return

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
      config.safety_order_percentage, config.safety_order_type,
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

  // --- Toggle-gated per-safety-order conditions + grace budget (advanced) ---
  const maxSafetyOrders = config.max_safety_orders ?? 5
  const graceSafetyOrders = config.grace_safety_orders ?? 0
  const totalSoRows = maxSafetyOrders + graceSafetyOrders

  const initialOverrides = getSoOverrides(config)
  const initialSoMode: SoOverrideMode =
    initialOverrides.find(o => o.mode === 'custom' || o.mode === 'escalate')?.mode || 'escalate'
  const [soCustomEnabled, setSoCustomEnabled] = useState(
    () => initialOverrides.length > 0,
  )
  const [soMode, setSoMode] = useState<SoOverrideMode>(() => initialSoMode)
  // Seeds from the config present at first render; later count changes flow
  // through the length-sync effect below, never a reseed (which would wipe
  // in-progress edits).
  const [soDraft, setSoDraft] = useState<SoDraftRow[]>(() =>
    seedSoDraftRows(config, safetyOrderExpression, maxSafetyOrders, graceSafetyOrders, initialSoMode),
  )

  // The wire carries ONLY engine keys — never UI-state keys.
  const soDraftToWire = useCallback((rows: SoDraftRow[]): SafetyOrderOverride[] =>
    rows
      .filter(r => !r.isGrace || r.customized)
      .map(r => ({
        order_number: r.order_number,
        mode: r.mode,
        conditions: r.conditions,
      })),
  [])

  // Keep draft length in step with max/grace counts: append a copy of the
  // previous order, truncate the tail only. Commits when enabled.
  const soCommitArmed = useRef(false)
  useEffect(() => {
    const first = !soCommitArmed.current
    soCommitArmed.current = true
    if (first || !soCustomEnabled) return
    onChange({ ...config, [SO_OVERRIDES_KEY]: soDraftToWire(soDraft) })
    // Commits on draft/mode changes only — keyed off state, never `config`,
    // so the commit itself can't retrigger this effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [soCustomEnabled, soDraft, soMode])

  useEffect(() => {
    setSoDraft(prev => {
      const want = (config.max_safety_orders ?? 5) + (config.grace_safety_orders ?? 0)
      const maxSO = config.max_safety_orders ?? 5
      if (prev.length === want) {
        // Refresh grace flags in case max moved without changing the total.
        let dirty = false
        const fixed = prev.map((r, i) => {
          const isGrace = i + 1 > maxSO
          if (r.isGrace !== isGrace || r.order_number !== i + 1) {
            dirty = true
            return { ...r, isGrace, order_number: i + 1 }
          }
          return r
        })
        return dirty ? fixed : prev
      }
      let next = [...prev]
      if (next.length < want) {
        while (next.length < want) {
          const prevRow = next[next.length - 1]
          const n = next.length + 1
          next.push(
            prevRow
              ? {
                  order_number: n,
                  mode: prevRow.mode,
                  conditions: deepCopyExpression(prevRow.conditions),
                  customized: false,
                  isGrace: n > maxSO,
                }
              : {
                  order_number: n,
                  mode: soMode,
                  conditions: deepCopyExpression(safetyOrderExpression),
                  customized: false,
                  isGrace: n > maxSO,
                },
          )
        }
      } else {
        next = next.slice(0, want)
      }
      return next.map((r, i) => ({ ...r, order_number: i + 1, isGrace: i + 1 > maxSO }))
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config.max_safety_orders, config.grace_safety_orders])

  const commitSoDraft = useCallback((rows: SoDraftRow[]) => {
    onChange({ ...config, [SO_OVERRIDES_KEY]: soDraftToWire(rows) })
  }, [config, onChange, soDraftToWire])

  const handleSoToggle = useCallback((enabled: boolean) => {
    setSoCustomEnabled(enabled)
    if (enabled) {
      commitSoDraft(soDraft)
    } else {
      // OFF strips every editor key; the draft stays in component state so
      // ON-then-OFF round-trips to the exact prior global config.
      onChange(stripSoEditorKeys(config))
    }
  }, [config, onChange, soDraft, commitSoDraft])

  const handleSoModeChange = useCallback((mode: SoOverrideMode) => {
    setSoMode(mode)
    const next = soDraft.map(r => ({ ...r, mode }))
    setSoDraft(next)
    commitSoDraft(next)
  }, [soDraft, commitSoDraft])

  const updateSoRow = useCallback((orderNumber: number, patch: Partial<SoDraftRow>) => {
    const next = soDraft.map(r =>
      r.order_number === orderNumber ? { ...r, ...patch } : r,
    )
    setSoDraft(next)
    commitSoDraft(next)
  }, [soDraft, commitSoDraft])

  const updateSoConditionTimeframe = useCallback((
    orderNumber: number,
    groupId: string,
    conditionId: string,
    timeframe: Timeframe,
  ) => {
    const next = soDraft.map(r => {
      if (r.order_number !== orderNumber) return r
      return {
        ...r,
        customized: true,
        conditions: {
          ...r.conditions,
          groups: r.conditions.groups.map(g =>
            g.id !== groupId ? g : {
              ...g,
              conditions: g.conditions.map(c =>
                c.id !== conditionId ? c : { ...c, timeframe },
              ),
            },
          ),
        },
      }
    })
    setSoDraft(next)
    commitSoDraft(next)
  }, [soDraft, commitSoDraft])

  // Global condition lookup by id for the escalate below-global warning.
  const globalConditionById = useMemo(() => {
    const map = new Map<string, Condition>()
    for (const g of safetyOrderExpression.groups) {
      for (const c of g.conditions) map.set(c.id, c)
    }
    return map
  }, [safetyOrderExpression])

  // Backend-resolved per-order preview (render-only; never eval locally).
  const [soPreview, setSoPreview] = useState<SoConditionPreviewResponse | null>(null)
  const soPreviewKey = soCustomEnabled
    ? JSON.stringify(soDraftToWire(soDraft)) + '|' + totalSoRows
    : ''
  useEffect(() => {
    if (!soCustomEnabled || soPreviewKey === '') {
      setSoPreview(null)
      return
    }
    let live = true
    botValidationApi
      .getSoConditionPreview(
        { ...config, [SO_OVERRIDES_KEY]: soDraftToWire(soDraft) },
        productIds || [],
      )
      .then(res => { if (live) setSoPreview(res) })
      .catch(() => { if (live) setSoPreview(null) })
    return () => { live = false }
    // Preview key already encodes draft+counts; `config` is read once per key.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [soCustomEnabled, soPreviewKey])

  // Grace budget cap text: null = follow config. Invalid input is refused
  // inline (red flash, never committed); empty = unbounded (null).
  const [graceCapText, setGraceCapText] = useState<string | null>(null)
  const graceCapCommitted = config[GRACE_BUDGET_PCT_KEY] as number | null | undefined
  const graceCapShown = graceCapText ?? (
    graceCapCommitted === null || graceCapCommitted === undefined ? '' : String(graceCapCommitted)
  )

  const flashSoError = useCallback((fieldKey: string) => {
    setErrorFields(prev => new Set(prev).add(fieldKey))
    if (errorTimeoutRef.current[fieldKey]) {
      clearTimeout(errorTimeoutRef.current[fieldKey])
    }
    errorTimeoutRef.current[fieldKey] = setTimeout(() => {
      setErrorFields(prev => {
        const next = new Set(prev)
        next.delete(fieldKey)
        return next
      })
    }, 1500)
  }, [])

  const commitGraceCapText = useCallback((raw: string, commitEmpty: boolean) => {
    const parsed = parseGraceBudgetCap(raw)
    if (parsed === undefined) {
      flashSoError(GRACE_BUDGET_PCT_KEY)
      return
    }
    if (parsed === null) {
      if (commitEmpty) updateConfig(GRACE_BUDGET_PCT_KEY, null)
      return
    }
    updateConfig(GRACE_BUDGET_PCT_KEY, parsed)
  }, [flashSoError, updateConfig])

  // Distinct quote markets from the selected pairs (e.g. ETH-BTC -> BTC).
  const graceMarkets = useMemo(() => {
    const ids = productIds || []
    const markets: string[] = []
    for (const id of ids) {
      const quote = id.includes('-') ? id.split('-').pop() as string : id
      if (quote && !markets.includes(quote)) markets.push(quote)
    }
    return markets
  }, [productIds])
  const graceByMarket = useMemo(
    () => (config[GRACE_BUDGET_BY_MARKET_KEY] as Record<string, number | null> | undefined) || {},
    [config],
  )

  const commitMarketGraceCap = useCallback((market: string, raw: string) => {
    const trimmed = raw.trim()
    if (trimmed === '') {
      const { [market]: _dropped, ...rest } = graceByMarket
      const { [GRACE_BUDGET_BY_MARKET_KEY]: _key, ...base } = config
      onChange(Object.keys(rest).length > 0
        ? { ...base, [GRACE_BUDGET_BY_MARKET_KEY]: rest }
        : base)
      return
    }
    const parsed = parseGraceBudgetCap(raw)
    if (parsed === undefined) {
      flashSoError(`${GRACE_BUDGET_BY_MARKET_KEY}:${market}`)
      return
    }
    updateConfig(GRACE_BUDGET_BY_MARKET_KEY, { ...graceByMarket, [market]: parsed })
  }, [config, graceByMarket, flashSoError, onChange, updateConfig])

  // Live empty-custom detection for the inline message (Save itself is
  // hard-blocked in useBotForm's handleSubmit gate).
  const emptyCustomSoInDraft = soCustomEnabled && soMode === 'custom'
    ? soDraft.find(r => (!r.isGrace || r.customized) && isExpressionEmpty(r.conditions))?.order_number ?? null
    : null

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
      <BaseOrderSection
        config={config}
        onChange={onChange}
        updateConfig={updateConfig}
        quoteCurrency={quoteCurrency}
        aggregateValue={aggregateValue}
        budgetPercentage={budgetPercentage}
        useBudgetCalculator={useBudgetCalculator}
        isFiatQuote={isFiatQuote}
        baseOrderExpression={baseOrderExpression}
        baseOrderKey={baseOrderKey}
        errorFields={errorFields}
        calculateMinPercentage={calculateMinPercentage}
        validateAndCorrectPercentage={validateAndCorrectPercentage}
        getBaseOrderSize={getBaseOrderSize}
      />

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
      <SafetyOrdersSection
        config={config}
        updateConfig={updateConfig}
        quoteCurrency={quoteCurrency}
        aggregateValue={aggregateValue}
        useBudgetCalculator={useBudgetCalculator}
        isFiatQuote={isFiatQuote}
        safetyOrderExpression={safetyOrderExpression}
        safetyOrderKey={safetyOrderKey}
        errorFields={errorFields}
        graceSafetyOrders={graceSafetyOrders}
        graceMarkets={graceMarkets}
        graceByMarket={graceByMarket}
        graceCapShown={graceCapShown}
        soCustomEnabled={soCustomEnabled}
        soMode={soMode}
        soDraft={soDraft}
        soPreview={soPreview}
        soServerWarnings={soServerWarnings}
        globalConditionById={globalConditionById}
        totalSoRows={totalSoRows}
        emptyCustomSoInDraft={emptyCustomSoInDraft}
        calculateMinSafetyOrderPercentage={calculateMinSafetyOrderPercentage}
        validateAndCorrectPercentage={validateAndCorrectPercentage}
        getSafetyOrderSize={getSafetyOrderSize}
        onToggleSo={handleSoToggle}
        onSoModeChange={handleSoModeChange}
        onUpdateSoRow={updateSoRow}
        onUpdateSoTimeframe={updateSoConditionTimeframe}
        onGraceCapText={setGraceCapText}
        onCommitGraceCap={commitGraceCapText}
        onCommitMarketGraceCap={commitMarketGraceCap}
      />
      )}

      {/* Take Profit Settings - hidden for pattern-based entries */}
      {!isPatternBasedEntry && (
      <TakeProfitSection
        config={config}
        updateConfig={updateConfig}
        takeProfitExpression={takeProfitExpression}
      />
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
            <div className="md:col-span-2">
              <label htmlFor="thin-book-exit-mode" className="block text-sm font-medium text-slate-300 mb-1">
                Thin-Book Exit
              </label>
              <select
                id="thin-book-exit-mode"
                value={config.thin_book_exit_mode || 'market_chunks'}
                onChange={(e) => updateConfig('thin_book_exit_mode', e.target.value)}
                className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
              >
                <option value="market_chunks">Market chunks (sell what the book can absorb)</option>
                <option value="limit_ladder">Limit ladder (rest limit sells above the profit floor)</option>
              </select>
              <p className="text-xs text-slate-400 mt-1">
                What to do when the order book is too thin to sell the whole position at your profit floor.
              </p>
            </div>
            {config.thin_book_exit_mode === 'limit_ladder' && (
              <>
                <div>
                  <label className="block text-sm font-medium text-slate-300 mb-1">Ladder Steps</label>
                  <input
                    type="number"
                    {...numericProps(config.thin_book_ladder_steps, 3, v => updateConfig('thin_book_ladder_steps', v), true)}
                    min="2"
                    max="5"
                    step="1"
                    className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
                  />
                  <p className="text-xs text-slate-400 mt-1">Number of resting limit sells (2-5)</p>
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-300 mb-1">Ladder Step %</label>
                  <input
                    type="number"
                    {...numericProps(config.thin_book_ladder_step_pct, 0.5, v => updateConfig('thin_book_ladder_step_pct', v))}
                    min="0.05"
                    max="5"
                    step="0.05"
                    className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
                  />
                  <p className="text-xs text-slate-400 mt-1">Price gap between steps, starting at the profit floor</p>
                </div>
              </>
            )}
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
                exchangeMinimum,
                config.safety_order_percentage ?? 50.0,
                config.safety_order_type ?? 'percentage_of_base'
              )

              if (!breakdown) {
                return (
                  <p className="text-xs text-slate-500">
                    Set a budget percentage above 0 to see the DCA budget breakdown.
                  </p>
                )
              }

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
