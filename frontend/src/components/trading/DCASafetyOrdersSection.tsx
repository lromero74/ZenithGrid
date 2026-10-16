import AdvancedConditionBuilder from './AdvancedConditionBuilder'
import type { Condition, ConditionExpression, Timeframe } from './AdvancedConditionBuilder'
import type { StrategyConfig } from '../../types'
import type { SoConditionPreviewResponse, SoServerWarning } from '../../services/api/bots'
import SafetyOrderRows, { type SoDraftRow } from './DCASafetyOrderRows'
import {
  numericProps,
  safeParseFloat,
  parseGraceBudgetCap,
  GRACE_BUDGET_PCT_KEY,
  GRACE_BUDGET_BY_MARKET_KEY,
  type SoOverrideMode,
} from './DCABudgetConfigForm.helpers'

export interface SafetyOrdersSectionProps {
  config: StrategyConfig
  updateConfig: (key: string, value: unknown) => void
  quoteCurrency: string
  aggregateValue: number | undefined
  useBudgetCalculator: boolean
  isFiatQuote: boolean
  safetyOrderExpression: ConditionExpression
  safetyOrderKey: string
  errorFields: Set<string>
  graceSafetyOrders: number
  graceMarkets: string[]
  graceByMarket: Record<string, number | null>
  graceCapShown: string
  soCustomEnabled: boolean
  soMode: SoOverrideMode
  soDraft: SoDraftRow[]
  soPreview: SoConditionPreviewResponse | null
  soServerWarnings: SoServerWarning[]
  globalConditionById: Map<string, Condition>
  totalSoRows: number
  emptyCustomSoInDraft: number | null
  calculateMinSafetyOrderPercentage: () => number
  validateAndCorrectPercentage: (fieldKey: string, currentValue: number, minValue: number) => void
  getSafetyOrderSize: () => number | '' | undefined
  onToggleSo: (enabled: boolean) => void
  onSoModeChange: (mode: SoOverrideMode) => void
  onUpdateSoRow: (orderNumber: number, patch: Partial<SoDraftRow>) => void
  onUpdateSoTimeframe: (
    orderNumber: number,
    groupId: string,
    conditionId: string,
    timeframe: Timeframe,
  ) => void
  onGraceCapText: (text: string | null) => void
  onCommitGraceCap: (raw: string, commitEmpty: boolean) => void
  onCommitMarketGraceCap: (market: string, raw: string) => void
}

// Safety Orders (DCA) card, including grace budget caps and the toggle-gated
// per-order customization rows. Pure presentational move from
// DCABudgetConfigForm — all state lives in the parent.
export default function SafetyOrdersSection({
  config,
  updateConfig,
  quoteCurrency,
  aggregateValue,
  useBudgetCalculator,
  isFiatQuote,
  safetyOrderExpression,
  safetyOrderKey,
  errorFields,
  graceSafetyOrders,
  graceMarkets,
  graceByMarket,
  graceCapShown,
  soCustomEnabled,
  soMode,
  soDraft,
  soPreview,
  soServerWarnings,
  globalConditionById,
  totalSoRows,
  emptyCustomSoInDraft,
  calculateMinSafetyOrderPercentage,
  validateAndCorrectPercentage,
  getSafetyOrderSize,
  onToggleSo,
  onSoModeChange,
  onUpdateSoRow,
  onUpdateSoTimeframe,
  onGraceCapText,
  onCommitGraceCap,
  onCommitMarketGraceCap,
}: SafetyOrdersSectionProps) {
  return (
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
            <label
              htmlFor="grace-budget-cap"
              className="block text-sm font-medium text-slate-300 mb-1"
            >
              Grace budget cap (% of deal)
            </label>
            <input
              id="grace-budget-cap"
              type="number"
              value={graceCapShown}
              onChange={(e) => {
                onGraceCapText(e.target.value)
                onCommitGraceCap(e.target.value, false)
              }}
              onBlur={(e) => {
                onCommitGraceCap(e.target.value, true)
                // Revert invalid text to the last committed value.
                if (parseGraceBudgetCap(e.target.value) === undefined) {
                  onGraceCapText(null)
                }
              }}
              min="0"
              step="0.1"
              placeholder="Unbounded"
              className={`w-full px-3 py-2 rounded border transition-colors duration-200 ${
                errorFields.has(GRACE_BUDGET_PCT_KEY)
                  ? 'border-red-500 bg-red-900/30 text-white'
                  : 'bg-slate-700 text-white border-slate-600'
              }`}
            />
            <p className="text-xs text-slate-400 mt-1">
              Cap on extra grace spend, as % of the deal&rsquo;s funded total.
              Empty = unbounded (today&rsquo;s behavior).
            </p>
            {errorFields.has(GRACE_BUDGET_PCT_KEY) && (
              <p className="text-xs text-red-400 mt-1">
                Grace budget cap must be greater than 0 — left unchanged. Clear the field for unbounded.
              </p>
            )}
          </div>

          {graceSafetyOrders > 0 && graceMarkets.length > 0 && (
            <div className="md:col-span-2">
              <p className="text-sm font-medium text-slate-300 mb-2">
                Per-market grace caps (% of deal, optional)
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {graceMarkets.map((market) => (
                  <div key={market} className="flex items-center gap-2">
                    <label
                      htmlFor={`grace-cap-${market}`}
                      className="text-xs text-slate-400 w-16 shrink-0"
                    >
                      {market}
                    </label>
                    <input
                      id={`grace-cap-${market}`}
                      type="number"
                      value={graceByMarket[market] ?? ''}
                      onChange={(e) => onCommitMarketGraceCap(market, e.target.value)}
                      onBlur={(e) => onCommitMarketGraceCap(market, e.target.value)}
                      min="0"
                      step="0.1"
                      placeholder="Use global cap"
                      className={`w-full bg-slate-700 text-white px-3 py-1.5 rounded border text-sm ${
                        errorFields.has(`${GRACE_BUDGET_BY_MARKET_KEY}:${market}`)
                          ? 'border-red-500 bg-red-900/30'
                          : 'border-slate-600'
                      }`}
                    />
                  </div>
                ))}
              </div>
              <p className="text-xs text-slate-400 mt-1">
                Empty = use the global cap above. Invalid values are refused inline.
              </p>
            </div>
          )}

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

        {/* Per-safety-order customization (advanced, toggle-gated) */}
        <div className="mt-3">
          <label className="flex items-center gap-2 text-sm font-medium text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={soCustomEnabled}
              onChange={(e) => onToggleSo(e.target.checked)}
              className="rounded border-slate-600 bg-slate-700 text-blue-500"
            />
            Customize per safety order (advanced)
          </label>
          {soCustomEnabled && (
            <div className="mt-3 space-y-3">
              <div
                role="radiogroup"
                aria-label="Per-order condition mode"
                className="flex items-center gap-4 text-sm text-slate-300"
              >
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="radio"
                    name="so-custom-mode"
                    checked={soMode === 'escalate'}
                    onChange={() => onSoModeChange('escalate')}
                    className="accent-blue-500"
                  />
                  Escalate timeframes
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="radio"
                    name="so-custom-mode"
                    checked={soMode === 'custom'}
                    onChange={() => onSoModeChange('custom')}
                    className="accent-blue-500"
                  />
                  Custom conditions
                </label>
              </div>
              <p className="text-xs text-slate-500">
                {soMode === 'escalate'
                  ? 'Each order inherits the global set with its own timeframe ladder.'
                  : 'Each order carries its own condition set, seeded from the global one.'}
              </p>
              {emptyCustomSoInDraft != null && (
                <p className="text-xs text-red-400">
                  SO{emptyCustomSoInDraft} has no conditions — it will never fill. Saving is blocked until it has conditions.
                </p>
              )}
              {totalSoRows === 0 && (
                <p className="text-xs text-slate-500">
                  No safety orders configured — raise Max Safety Orders to customize per order.
                </p>
              )}
              <SafetyOrderRows
                rows={soDraft}
                soMode={soMode}
                globalConditionById={globalConditionById}
                soPreview={soPreview}
                soServerWarnings={soServerWarnings}
                onUpdateRow={onUpdateSoRow}
                onUpdateTimeframe={onUpdateSoTimeframe}
              />
            </div>
          )}
        </div>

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
  )
}
