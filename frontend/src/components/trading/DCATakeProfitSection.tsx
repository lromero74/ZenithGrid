import AdvancedConditionBuilder from './AdvancedConditionBuilder'
import type { ConditionExpression } from './AdvancedConditionBuilder'
import type { StrategyConfig } from '../../types'
import { numericProps } from './DCABudgetConfigForm.helpers'

export interface TakeProfitSectionProps {
  config: StrategyConfig
  updateConfig: (key: string, value: unknown) => void
  takeProfitExpression: ConditionExpression
}

// Take Profit / Exit card. Pure presentational move from DCABudgetConfigForm —
// all state lives in the parent.
export default function TakeProfitSection({
  config,
  updateConfig,
  takeProfitExpression,
}: TakeProfitSectionProps) {
  return (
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
  )
}
