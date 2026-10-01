import React from 'react'
import type { StrategyParameter, AggregateValue, StrategyDefinition, StrategyConfig } from '../../../types'
import DCABudgetConfigForm from '../../../components/trading/DCABudgetConfigForm'
import PhaseConditionSelector, { type PhaseCondition } from '../../../components/trading/PhaseConditionSelector'
import { isParameterVisible, computeEffectiveAggregateValues } from '../../../components/bots'
import type { BotFormData } from '../../../components/bots'
import { getConfiguredMaxConcurrentDeals } from '../../../components/bots'
import type { RebalanceStatus } from '../../../services/api'

interface StrategyConfigSectionProps {
  formData: BotFormData
  setFormData: (data: BotFormData) => void
  selectedStrategy: StrategyDefinition | undefined
  handleParamChange: (paramName: string, value: unknown) => void
  aggregateData?: AggregateValue
  rebalanceStatus?: RebalanceStatus
  isPaperTrading?: boolean
  effectiveMaxDeals: number
  backendEffectiveCeiling?: number | null
}

/**
 * Renders a single strategy parameter input based on its
 * type (bool, select, text, number, conditions, toggle).
 */
function ParameterInput({
  param,
  formData,
  handleParamChange,
}: {
  param: StrategyParameter
  formData: BotFormData
  handleParamChange: (name: string, value: unknown) => void
}) {
  const value = formData.strategy_config[param.name]

  // Special: position_control_mode toggle switch
  if (
    param.name === 'position_control_mode' &&
    param.options &&
    param.options.length === 2
  ) {
    const isAiDirected = value === 'ai_directed'
    return (
      <div className="flex items-center justify-between bg-slate-700 rounded-lg p-4 border border-slate-600">
        <div className="flex-1">
          <div className="text-sm font-medium text-white mb-1">
            {isAiDirected
              ? '🤖 AI-Directed Mode'
              : '⚙️ Strict Parameters Mode'}
          </div>
          <div className="text-xs text-slate-400">
            {isAiDirected
              ? 'AI dynamically controls position sizes within budget limits'
              : 'Use fixed parameters for all position sizing'}
          </div>
        </div>
        <label className="relative inline-flex items-center cursor-pointer ml-4">
          <input
            type="checkbox"
            checked={isAiDirected}
            onChange={(e) =>
              handleParamChange(
                param.name,
                e.target.checked ? 'ai_directed' : 'strict'
              )
            }
            className="sr-only peer"
          />
          <div className="w-14 h-7 bg-slate-600 peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-purple-500 rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-slate-300 after:border after:rounded-full after:h-6 after:w-6 after:transition-all peer-checked:bg-purple-600"></div>
        </label>
      </div>
    )
  }

  // Conditions type (condition builder for indicators)
  if ((param.type as string) === 'conditions') {
    return (
      <PhaseConditionSelector
        title={param.display_name || ''}
        description={param.description || ''}
        conditions={
          (formData.strategy_config[param.name] as PhaseCondition[]) || []
        }
        onChange={(conditions) =>
          handleParamChange(param.name, conditions)
        }
        allowMultiple={true}
      />
    )
  }

  // Boolean checkbox
  if (param.type === 'bool') {
    return (
      <label className="flex items-center space-x-2">
        <input
          type="checkbox"
          checked={!!value}
          onChange={(e) =>
            handleParamChange(
              param.name,
              e.target.checked
            )
          }
          className="rounded border-slate-600 bg-slate-700 text-blue-500"
        />
        <span className="text-sm text-slate-300">
          {param.description}
        </span>
      </label>
    )
  }

  // Select dropdown
  if (param.options && param.options.length > 0) {
    return (
      <select
        value={String(value)}
        onChange={(e) =>
          handleParamChange(param.name, e.target.value)
        }
        className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
      >
        {param.options.map((opt) => (
          <option key={opt} value={opt}>
            {opt === '' ? '(provider default)' : opt}
          </option>
        ))}
      </select>
    )
  }

  // Multiline text
  if (param.type === 'text') {
    return (
      <div>
        <textarea
          value={(value as string) || ''}
          onChange={(e) =>
            handleParamChange(param.name, e.target.value)
          }
          rows={4}
          placeholder={
            param.name === 'custom_instructions'
              ? 'Add any specific instructions for the AI (e.g., "Focus on BTC pairs", "Avoid trading during low volume hours")'
              : param.description
          }
          className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white resize-y"
        />
        {param.name === 'custom_instructions' && (
          <div className="mt-2 text-xs text-slate-400 bg-slate-800/50 rounded p-3 border border-slate-700">
            <p className="font-medium text-slate-300 mb-1">
              Default AI Instructions:
            </p>
            <p className="text-slate-400">
              The AI will analyze market data, sentiment,
              and news to make intelligent trading
              decisions. It will be{' '}
              {formData.strategy_config?.risk_tolerance ||
                'moderate'}{' '}
              in its recommendations and will never sell
              at a loss. Your custom instructions will be
              added to guide its specific trading behavior.
            </p>
          </div>
        )}
      </div>
    )
  }

  // Number / text input
  const inputType =
    param.type === 'int' || param.type === 'float'
      ? 'number'
      : 'text'
  const step =
    param.type === 'float'
      ? 'any'
      : param.type === 'int'
        ? '1'
        : undefined

  const displayValue =
    value === undefined ||
    value === null ||
    (typeof value === 'number' && isNaN(value))
      ? ''
      : (value as string | number)

  return (
    <input
      type={inputType}
      step={step}
      min={param.min_value}
      max={param.max_value}
      value={displayValue}
      onChange={(e) => {
        const rawVal = e.target.value
        let val
        if (param.type === 'float') {
          val =
            rawVal === '' ? undefined : parseFloat(rawVal)
          if (typeof val === 'number' && isNaN(val))
            val = undefined
        } else if (param.type === 'int') {
          val =
            rawVal === '' ? undefined : parseInt(rawVal)
          if (typeof val === 'number' && isNaN(val))
            val = undefined
        } else {
          val = rawVal
        }
        handleParamChange(param.name, val)
      }}
      onBlur={() => {
        let currentValue =
          formData.strategy_config[param.name]
        if (
          currentValue === undefined ||
          currentValue === null ||
          currentValue === ''
        ) {
          currentValue = param.default
        }
        if (param.type === 'int' || param.type === 'float') {
          const num = Number(currentValue)
          if (!isNaN(num)) {
            let clamped = num
            if (param.max_value !== undefined && param.max_value !== null) {
              clamped = Math.min(clamped, Number(param.max_value))
            }
            if (param.min_value !== undefined && param.min_value !== null) {
              clamped = Math.max(clamped, Number(param.min_value))
            }
            if (clamped !== num) {
              handleParamChange(param.name, clamped)
            }
          }
        }
      }}
      className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
    />
  )
}

// ─── Dynamic soft ceiling ────────────────────────────────────────────────
// Frontend is display + inputs only: the `dynamic_soft_ceiling` /
// `dynamic_soft_ceiling_window_days` strategy_config keys and the computed
// cap are backend-authoritative. The cap is read through the existing
// `soft_ceiling_effective_max` path (`backendEffectiveCeiling`) — the same
// pattern as the static ceiling. Dynamic without `enable_soft_ceiling` is a
// backend no-op, hence the hint below.
export const DYNAMIC_SOFT_CEILING = {
  enabledKey: 'dynamic_soft_ceiling',
  windowKey: 'dynamic_soft_ceiling_window_days',
  defaultWindowDays: 30,
  minWindowDays: 7,
  maxWindowDays: 90,
} as const

export function resolveDynamicWindowDays(
  config: StrategyConfig
): number {
  const raw = Number(
    config[DYNAMIC_SOFT_CEILING.windowKey]
  )
  if (!Number.isFinite(raw))
    return DYNAMIC_SOFT_CEILING.defaultWindowDays
  const days = Math.floor(raw)
  return Math.min(
    DYNAMIC_SOFT_CEILING.maxWindowDays,
    Math.max(DYNAMIC_SOFT_CEILING.minWindowDays, days)
  )
}

export interface DynamicCeilingStatus {
  enabled: boolean
  windowDays: number
  showNoopHint: boolean
  showCap: boolean
  cap: number | null
}

export function getDynamicCeilingStatus(
  config: StrategyConfig,
  backendEffectiveCeiling?: number | null
): DynamicCeilingStatus {
  const enabled =
    config[DYNAMIC_SOFT_CEILING.enabledKey] === true
  const softCeilingEnabled =
    config.enable_soft_ceiling === true
  const showNoopHint = enabled && !softCeilingEnabled
  const showCap = enabled && softCeilingEnabled
  return {
    enabled,
    windowDays: resolveDynamicWindowDays(config),
    showNoopHint,
    showCap,
    cap: showCap ? (backendEffectiveCeiling ?? null) : null,
  }
}

/**
 * Dynamic soft-ceiling toggle + lookback window, rendered beside the
 * existing soft-ceiling controls. A null cap (new bot, no review yet)
 * shows a learning state — never 0.
 */
export function DynamicSoftCeilingControls({
  config,
  backendEffectiveCeiling,
  onParamChange,
}: {
  config: StrategyConfig
  backendEffectiveCeiling?: number | null
  onParamChange: (name: string, value: unknown) => void
}) {
  const status = getDynamicCeilingStatus(
    config,
    backendEffectiveCeiling
  )

  return (
    <div className="bg-slate-800 rounded-lg p-4 border border-slate-700">
      <label className="flex items-center gap-2 text-sm font-medium text-slate-300 cursor-pointer group">
        <input
          type="checkbox"
          checked={status.enabled}
          onChange={(e) => {
            const checked = e.target.checked
            onParamChange(
              DYNAMIC_SOFT_CEILING.enabledKey,
              checked
            )
            if (
              checked &&
              config[DYNAMIC_SOFT_CEILING.windowKey] ==
                null
            ) {
              onParamChange(
                DYNAMIC_SOFT_CEILING.windowKey,
                DYNAMIC_SOFT_CEILING.defaultWindowDays
              )
            }
          }}
          className="rounded border-slate-600 bg-slate-700 text-blue-500"
        />
        <span className="group-hover:text-white transition-colors">
          Dynamic soft ceiling
        </span>
      </label>
      <p className="text-xs text-slate-400 mt-1 ml-6">
        Let the deal cap follow recent trading over a
        rolling window. The backend sets the cap — this
        only turns tracking on.
      </p>

      {status.enabled && (
        <div className="mt-3 ml-6">
          <label
            htmlFor="dynamic-soft-ceiling-window"
            className="block text-sm font-medium text-slate-300 mb-1"
          >
            Trading history window{' '}
            <span className="text-slate-400 text-xs ml-1">
              (7 - 90 days)
            </span>
          </label>
          <input
            id="dynamic-soft-ceiling-window"
            type="number"
            min={DYNAMIC_SOFT_CEILING.minWindowDays}
            max={DYNAMIC_SOFT_CEILING.maxWindowDays}
            step={1}
            value={status.windowDays}
            onChange={(e) => {
              if (e.target.value === '') return
              const v = parseInt(e.target.value, 10)
              if (!isNaN(v)) {
                onParamChange(
                  DYNAMIC_SOFT_CEILING.windowKey,
                  v
                )
              }
            }}
            onBlur={(e) => {
              const raw =
                e.target.value === ''
                  ? NaN
                  : parseInt(e.target.value, 10)
              onParamChange(
                DYNAMIC_SOFT_CEILING.windowKey,
                resolveDynamicWindowDays({
                  ...config,
                  [DYNAMIC_SOFT_CEILING.windowKey]: raw,
                })
              )
            }}
            className="w-full bg-slate-700 text-white px-3 py-2 rounded border border-slate-600"
          />
        </div>
      )}

      {status.showNoopHint && (
        <p className="text-xs text-amber-400 mt-2 ml-6">
          Turn on the soft ceiling for this to take
          effect — dynamic mode does nothing until the
          soft ceiling is on.
        </p>
      )}

      {status.showCap && (
        <p className="text-xs mt-2 ml-6 text-blue-400 font-medium">
          {status.cap != null
            ? `Current dynamic cap: ${status.cap} deals`
            : 'Learning from recent trading — the dynamic cap shows up after the first review.'}
        </p>
      )}
    </div>
  )
}

/**
 * Renders strategy configuration section with
 * dynamic parameters, grouped by category.
 */
export function StrategyConfigSection({
  formData,
  setFormData,
  selectedStrategy,
  handleParamChange,
  aggregateData,
  rebalanceStatus,
  isPaperTrading,
  effectiveMaxDeals,
  backendEffectiveCeiling,
}: StrategyConfigSectionProps) {
  if (
    !selectedStrategy ||
    (selectedStrategy.id !== 'conditional_dca' &&
      selectedStrategy.id !== 'indicator_based' &&
      selectedStrategy.parameters.length === 0)
  ) {
    return null
  }

  const quoteCurrency = formData.product_ids.length > 0
    ? formData.product_ids[0].split('-')[1]
    : 'BTC'

  const { effectiveQuoteValue, effectiveUsdValue, effectiveBtcValue, effectiveEthValue } = computeEffectiveAggregateValues(
    quoteCurrency,
    aggregateData,
    rebalanceStatus,
  )

  // Helper to render a single parameter input
  const renderParameterInput = (
    param: StrategyParameter
  ) => (
    <ParameterInput
      param={param}
      formData={formData}
      handleParamChange={handleParamChange}
    />
  )

  return (
    <div className="border-b border-slate-700 pb-6">
      <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="text-blue-400">
          {formData.strategy_type === 'ai_autonomous'
            ? '6'
            : '7'}
          .
        </span>{' '}
        Strategy Parameters
      </h3>

      {formData.strategy_type === 'conditional_dca' ||
      formData.strategy_type === 'indicator_based' ? (
        <>
          <DCABudgetConfigForm
            config={formData.strategy_config}
            onChange={(newConfig) =>
              setFormData({
                ...formData,
                strategy_config: newConfig,
              })
            }
            quoteCurrency={quoteCurrency}
            aggregateBtcValue={effectiveBtcValue}
            aggregateUsdValue={effectiveUsdValue}
            aggregateEthValue={effectiveEthValue}
            aggregateQuoteValue={effectiveQuoteValue}
            budgetPercentage={formData.budget_percentage}
            productIds={formData.product_ids}
            numPairs={formData.product_ids.length}
            splitBudget={formData.split_budget_across_pairs}
            maxConcurrentDeals={
              getConfiguredMaxConcurrentDeals(formData.strategy_config)
            }
            effectiveMaxDeals={effectiveMaxDeals}
            backendEffectiveCeiling={backendEffectiveCeiling}
          />
          <div className="mt-4">
            <DynamicSoftCeilingControls
              config={formData.strategy_config}
              backendEffectiveCeiling={backendEffectiveCeiling}
              onParamChange={handleParamChange}
            />
          </div>
        </>
      ) : selectedStrategy.parameters.length > 0 ? (
        <StrategyParameterGroups
          formData={formData}
          setFormData={setFormData}
          selectedStrategy={selectedStrategy}
          handleParamChange={handleParamChange}
          renderParameterInput={renderParameterInput}
          isPaperTrading={isPaperTrading}
          effectiveMaxDeals={effectiveMaxDeals}
        />
      ) : null}
    </div>
  )
}

/**
 * Renders grouped strategy parameters with AI/manual
 * sizing toggle and budget allocation sections.
 */
function StrategyParameterGroups({
  formData,
  setFormData,
  selectedStrategy,
  handleParamChange,
  renderParameterInput,
  isPaperTrading,
  effectiveMaxDeals,
}: {
  formData: BotFormData
  setFormData: (data: BotFormData) => void
  selectedStrategy: StrategyDefinition | undefined
  handleParamChange: (name: string, value: unknown) => void
  renderParameterInput: (
    param: StrategyParameter
  ) => React.ReactNode
  isPaperTrading?: boolean
  effectiveMaxDeals: number
}) {
  const useManualSizing =
    formData.strategy_config.use_manual_sizing === true

  // Parameters rendered in custom budget section
  const customBudgetParams = [
    'use_manual_sizing',
    'max_concurrent_deals',
    'max_simultaneous_same_pair',
  ]

  // Group parameters, excluding custom budget params
  const parametersByGroup =
    (selectedStrategy?.parameters ?? []).reduce(
      (
        acc: Record<string, StrategyParameter[]>,
        param: StrategyParameter
      ) => {
        if (
          !isParameterVisible(
            param,
            formData.strategy_config,
            isPaperTrading,
          )
        )
          return acc
        if (customBudgetParams.includes(param.name))
          return acc
        const group = param.group || 'Other'
        if (!acc[group]) acc[group] = []
        acc[group].push(param)
        return acc
      },
      {} as Record<string, StrategyParameter[]>
    )

  const maxConcurrentDealsParam =
    selectedStrategy?.parameters.find(
      (p: StrategyParameter) =>
        p.name === 'max_concurrent_deals'
    )
  const maxSimSamePairParam =
    selectedStrategy?.parameters.find(
      (p: StrategyParameter) =>
        p.name === 'max_simultaneous_same_pair'
    )

  // Group display order
  const alwaysShowGroups = [
    'Control Mode',
    'AI Configuration',
    'Analysis Timing',
    'Web Search (Optional)',
  ]
  const aiBudgetGroups = [
    'Budget & Position Sizing',
    'DCA (Safety Orders)',
  ]
  const manualSizingGroups = ['Manual Order Sizing']
  const alwaysShowAfterGroups = [
    'Profit & Exit',
    'Market Filters',
    'Other',
  ]
  const nonAIStrategyGroups = [
    'Pattern Detection',
    'Risk Management',
    'Budget',
  ]

  const isNonAIStrategy =
    formData.strategy_type === 'bull_flag' ||
    !selectedStrategy?.parameters.some(
      (p: StrategyParameter) =>
        p.group === 'AI Configuration'
    )

  // Helper to render a parameter group
  const renderGroup = (groupName: string) => {
    const groupParams = parametersByGroup[groupName]
    if (!groupParams || groupParams.length === 0)
      return null

    return (
      <div
        key={groupName}
        className="bg-slate-750 rounded-lg p-4 border border-slate-700"
      >
        <h4 className="text-sm font-semibold text-slate-300 mb-4 border-b border-slate-600 pb-2">
          {groupName}
        </h4>
        <div className="space-y-4">
          {groupParams.map((param: StrategyParameter) => (
            <div key={param.name}>
              <label className="block text-sm font-medium mb-2">
                {param.display_name || param.description}
                {param.min_value !== undefined &&
                  param.max_value !== undefined && (
                    <span className="text-slate-400 text-xs ml-2">
                      ({param.min_value} -{' '}
                      {param.max_value})
                    </span>
                  )}
              </label>
              {param.description && param.display_name && (
                <p className="text-xs text-slate-400 mb-2">
                  {param.description}
                </p>
              )}
              {renderParameterInput(param)}

              {/* Preset threshold values for risk_tolerance */}
              {param.name === 'risk_tolerance' &&
                formData.strategy_config.risk_tolerance &&
                formData.strategy_config.risk_tolerance !==
                  'manual' && (
                  <RiskTolerancePresets
                    riskTolerance={
                      formData.strategy_config
                        .risk_tolerance
                    }
                  />
                )}
            </div>
          ))}
        </div>
      </div>
    )
  }

  // Non-AI strategies (e.g., bull_flag)
  if (isNonAIStrategy) {
    return (
      <div className="space-y-6">
        {nonAIStrategyGroups.map(renderGroup)}
        {renderGroup('Other')}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {alwaysShowGroups.map(renderGroup)}

      {/* Manual vs AI Sizing Toggle */}
      <div className="bg-gradient-to-r from-purple-900/30 to-blue-900/30 rounded-lg p-4 border border-purple-700/50">
        <div className="flex items-center justify-between">
          <div className="flex-1">
            <h4 className="text-sm font-semibold text-white mb-1">
              Order Sizing Mode
            </h4>
            <p className="text-xs text-slate-400">
              {useManualSizing
                ? 'Manual: Fixed percentages based on total portfolio value'
                : 'AI-Directed: AI determines allocation within budget limits'}
            </p>
          </div>
          <label className="relative inline-flex items-center cursor-pointer ml-4">
            <input
              type="checkbox"
              checked={useManualSizing}
              onChange={(e) =>
                handleParamChange(
                  'use_manual_sizing',
                  e.target.checked
                )
              }
              className="sr-only peer"
            />
            <div className="w-14 h-7 bg-slate-600 peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-purple-500 rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-slate-300 after:border after:rounded-full after:h-6 after:w-6 after:transition-all peer-checked:bg-purple-600"></div>
            <span className="ml-3 text-sm font-medium text-slate-300">
              {useManualSizing ? 'Manual' : 'AI'}
            </span>
          </label>
        </div>
      </div>

      {/* Bot Budget Allocation */}
      <div className="bg-slate-750 rounded-lg p-4 border border-slate-700">
        <h4 className="text-sm font-semibold text-slate-300 mb-4 border-b border-slate-600 pb-2">
          {useManualSizing
            ? 'Position Limits'
            : 'Bot Budget Allocation'}
        </h4>
        <div className="space-y-4">
          {/* Max Concurrent Positions */}
          {maxConcurrentDealsParam && (
            <div>
              <label className="block text-sm font-medium mb-2">
                {maxConcurrentDealsParam.display_name ||
                  'Max Concurrent Positions'}
                <span className="text-slate-400 text-xs ml-2">
                  ({maxConcurrentDealsParam.min_value} -{' '}
                  {effectiveMaxDeals})
                </span>
              </label>
              <p className="text-xs text-slate-400 mb-2">
                {maxConcurrentDealsParam.description}
              </p>
              {renderParameterInput({
                ...maxConcurrentDealsParam,
                max_value: effectiveMaxDeals
              })}
            </div>
          )}

          {/* Max Simultaneous Same Pair */}
          {maxSimSamePairParam && (
            <div>
              <label className="block text-sm font-medium mb-2 flex items-center gap-1">
                {maxSimSamePairParam.display_name ||
                  'Max Simultaneous Deals (Same Pair)'}
                <span className="text-slate-400 text-xs ml-1">
                  (1 - 100)
                </span>
                <span
                  className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-slate-600 text-slate-300 text-xs cursor-help"
                  title="Controls how many positions can be open on the SAME trading pair simultaneously. A new deal for the same pair only opens after ALL existing deals on that pair have exhausted their safety orders."
                >
                  i
                </span>
              </label>
              <p className="text-xs text-slate-400 mb-2">
                {maxSimSamePairParam.description}
              </p>
              {renderParameterInput({
                ...maxSimSamePairParam,
                max_value: 100
              })}
            </div>
          )}

          {/* Budget Percentage - AI mode only */}
          {!useManualSizing && (
            <div>
              <label className="block text-sm font-medium mb-2">
                Budget Percentage{' '}
                <span className="text-slate-400 text-xs ml-2">
                  (% of aggregate portfolio)
                </span>
              </label>
              <p className="text-xs text-slate-400 mb-2">
                AI determines order sizes within this
                budget allocation.
              </p>
              <div className="flex items-center gap-2">
                <input
                  type="number"
                  step="0.1"
                  min="0"
                  max="150"
                  value={
                    formData.budget_percentage ===
                      undefined ||
                    formData.budget_percentage === null
                      ? ''
                      : formData.budget_percentage
                  }
                  onChange={(e) => {
                    const val = e.target.value
                    setFormData({
                      ...formData,
                      budget_percentage:
                        val === ''
                          ? undefined
                          : parseFloat(val),
                    })
                  }}
                  onBlur={(e) => {
                    if (
                      e.target.value === '' ||
                      isNaN(parseFloat(e.target.value))
                    ) {
                      setFormData({
                        ...formData,
                        budget_percentage: 0,
                      })
                    }
                  }}
                  className="flex-1 rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white font-mono text-sm"
                  placeholder="0.0"
                />
                <span className="text-slate-400 font-medium">
                  %
                </span>
              </div>
              <p className="text-xs text-slate-500 mt-1">
                Recommended: 33% for 3 bots, 50% for 2
                bots, 100% for 1 bot. Max 150%.
              </p>
            </div>
          )}

          {/* Budget Splitting - AI mode, multi-pair */}
          {!useManualSizing &&
            formData.product_ids.length > 1 && (
              <div className="bg-blue-900/20 border border-blue-700/50 rounded-lg p-3">
                <label className="flex items-start space-x-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={
                      formData.split_budget_across_pairs
                    }
                    onChange={(e) =>
                      setFormData({
                        ...formData,
                        split_budget_across_pairs:
                          e.target.checked,
                      })
                    }
                    className="mt-1 rounded border-slate-500"
                  />
                  <div className="flex-1">
                    <div className="font-medium text-white text-sm mb-1">
                      Split Budget Across Pairs
                    </div>
                    <div className="text-xs text-slate-300">
                      {formData.split_budget_across_pairs ? (
                        <>
                          <span className="text-green-400">
                            Enabled:
                          </span>{' '}
                          Budget divided by{' '}
                          {formData.strategy_config
                            ?.max_concurrent_deals || 1}{' '}
                          max concurrent deals.
                        </>
                      ) : (
                        <>
                          <span className="text-yellow-400">
                            Disabled:
                          </span>{' '}
                          Each deal gets full budget
                          allocation.
                        </>
                      )}
                    </div>
                  </div>
                </label>
              </div>
            )}
        </div>
      </div>

      {/* Conditional budget groups */}
      {useManualSizing
        ? manualSizingGroups.map(renderGroup)
        : aiBudgetGroups.map(renderGroup)}

      {/* Always-show groups after budget */}
      {alwaysShowAfterGroups.map(renderGroup)}
    </div>
  )
}

/**
 * Renders preset confidence threshold values
 * for the selected risk tolerance level.
 */
function RiskTolerancePresets({
  riskTolerance,
}: {
  riskTolerance: string
}) {
  const presets: Record<
    string,
    { open: string; dca: string; sell: string }
  > = {
    aggressive: {
      open: '70%',
      dca: '65%',
      sell: '60%',
    },
    moderate: {
      open: '75%',
      dca: '70%',
      sell: '65%',
    },
    conservative: {
      open: '80%',
      dca: '75%',
      sell: '70%',
    },
  }

  const values = presets[riskTolerance]
  if (!values) return null

  return (
    <div className="mt-2 p-3 bg-blue-900/20 border border-blue-700/50 rounded text-xs">
      <p className="font-semibold text-blue-400 mb-2">
        Preset Confidence Thresholds:
      </p>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-slate-300">
        <div>
          Open:{' '}
          <span className="text-white font-semibold">
            {values.open}
          </span>
        </div>
        <div>
          DCA:{' '}
          <span className="text-white font-semibold">
            {values.dca}
          </span>
        </div>
        <div>
          Sell:{' '}
          <span className="text-white font-semibold">
            {values.sell}
          </span>
        </div>
      </div>
    </div>
  )
}
