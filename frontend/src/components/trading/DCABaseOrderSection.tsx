import AdvancedConditionBuilder from './AdvancedConditionBuilder'
import type { ConditionExpression } from './AdvancedConditionBuilder'
import type { StrategyConfig } from '../../types'
import { safeParseFloat } from './DCABudgetConfigForm.helpers'

export interface BaseOrderSectionProps {
  config: StrategyConfig
  onChange: (config: StrategyConfig) => void
  updateConfig: (key: string, value: unknown) => void
  quoteCurrency: string
  aggregateValue: number | undefined
  budgetPercentage: number | undefined
  useBudgetCalculator: boolean
  isFiatQuote: boolean
  baseOrderExpression: ConditionExpression
  baseOrderKey: string
  errorFields: Set<string>
  calculateMinPercentage: () => number
  validateAndCorrectPercentage: (fieldKey: string, currentValue: number, minValue: number) => void
  getBaseOrderSize: () => number | '' | undefined
}

// Base Order card. Pure presentational move from DCABudgetConfigForm — all
// state and callbacks live in the parent.
export default function BaseOrderSection({
  config,
  onChange,
  updateConfig,
  quoteCurrency,
  aggregateValue,
  budgetPercentage,
  useBudgetCalculator,
  isFiatQuote,
  baseOrderExpression,
  baseOrderKey,
  errorFields,
  calculateMinPercentage,
  validateAndCorrectPercentage,
  getBaseOrderSize,
}: BaseOrderSectionProps) {
  return (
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
  )
}
