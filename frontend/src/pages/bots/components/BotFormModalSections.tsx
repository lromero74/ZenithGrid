import type { Bot, BotCreate, StrategyDefinition, MutationLike } from '../../../types'
import type { BotTemplate } from '../../../services/api'
import type {
  BotFormData,
  ValidationWarning,
  ValidationError,
  TradingPair,
} from '../../../components/bots'
import { CategoryBadge } from './CoinCategorySelector'
import type { BlockingState } from './SpeculativePresetPanel'
import { softBlockReason } from '../../../components/trading/softBlock'
import type { SoftBlockSelectorData } from '../hooks/useBotForm'

// ========================================
// Small, focused sub-sections below
// ========================================

export function TemplateSelector({
  templates,
  loadTemplate,
}: {
  templates: BotTemplate[]
  loadTemplate: (id: number) => void
}) {
  return (
    <div className="bg-gradient-to-r from-blue-900/20 to-purple-900/20 border border-blue-700/50 rounded-lg p-4">
      <label className="block text-sm font-medium mb-2">
        Start from Template (Optional)
      </label>
      <select
        value=""
        onChange={(e) => {
          if (e.target.value) {
            loadTemplate(parseInt(e.target.value))
          }
        }}
        className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
      >
        <option value="">
          Select a template to pre-fill settings...
        </option>
        {templates.map((template: BotTemplate) => (
          <option key={template.id} value={template.id}>
            {template.is_default ? '* ' : ''}
            {template.name} - {template.description}
          </option>
        ))}
      </select>
      <p className="text-xs text-slate-400 mt-2">
        Templates provide quick-start configurations. You
        can customize all settings after selection.
      </p>
    </div>
  )
}

export function BasicInfoSection({
  formData,
  setFormData,
}: {
  formData: BotFormData
  setFormData: (data: BotFormData) => void
}) {
  return (
    <div className="border-b border-slate-700 pb-6">
      <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="text-blue-400">1.</span> Basic
        Information
      </h3>

      <div className="mb-4">
        <label className="block text-sm font-medium mb-2">
          Bot Name *
        </label>
        <input
          type="text"
          value={formData.name}
          onChange={(e) =>
            setFormData({
              ...formData,
              name: e.target.value,
            })
          }
          className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
          placeholder="My Trading Bot"
          required
        />
      </div>

      <div>
        <label className="block text-sm font-medium mb-2">
          Description
        </label>
        <textarea
          value={formData.description}
          onChange={(e) =>
            setFormData({
              ...formData,
              description: e.target.value,
            })
          }
          className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
          placeholder="Optional description"
          rows={2}
        />
      </div>
    </div>
  )
}

export function MarketTypeSection({
  formData,
  setFormData,
}: {
  formData: BotFormData
  setFormData: (data: BotFormData) => void
}) {
  return (
    <div className="border-b border-slate-700 pb-6">
      <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="text-blue-400">2.</span> Market
        Type
      </h3>
      <div className="flex gap-3">
        <button
          type="button"
          onClick={() =>
            setFormData({
              ...formData,
              market_type: 'spot',
            })
          }
          className={`flex-1 py-2 px-4 rounded border text-sm font-medium transition-colors ${
            formData.market_type === 'spot'
              ? 'border-blue-500 bg-blue-500/20 text-blue-400'
              : 'border-slate-600 bg-slate-700 text-slate-400 hover:border-slate-500'
          }`}
        >
          Spot Trading
        </button>
        <button
          type="button"
          onClick={() =>
            setFormData({
              ...formData,
              market_type: 'perps',
            })
          }
          className={`flex-1 py-2 px-4 rounded border text-sm font-medium transition-colors ${
            formData.market_type === 'perps'
              ? 'border-purple-500 bg-purple-500/20 text-purple-400'
              : 'border-slate-600 bg-slate-700 text-slate-400 hover:border-slate-500'
          }`}
        >
          Perpetual Futures
        </button>
      </div>

      {formData.market_type === 'perps' && (
        <PerpsConfig
          formData={formData}
          setFormData={setFormData}
        />
      )}
    </div>
  )
}

export function PerpsConfig({
  formData,
  setFormData,
}: {
  formData: BotFormData
  setFormData: (data: BotFormData) => void
}) {
  return (
    <div className="mt-4 space-y-3 p-4 bg-purple-500/5 border border-purple-500/20 rounded">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="block text-xs font-medium text-slate-400 mb-1">
            Leverage (1-10x)
          </label>
          <input
            type="number"
            min={1}
            max={10}
            value={
              formData.strategy_config.leverage || 1
            }
            onChange={(e) =>
              setFormData({
                ...formData,
                strategy_config: {
                  ...formData.strategy_config,
                  leverage:
                    parseInt(e.target.value) || 1,
                },
              })
            }
            className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white text-sm"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-400 mb-1">
            Margin Type
          </label>
          <select
            value={
              formData.strategy_config.margin_type ||
              'CROSS'
            }
            onChange={(e) =>
              setFormData({
                ...formData,
                strategy_config: {
                  ...formData.strategy_config,
                  margin_type: e.target.value,
                },
              })
            }
            className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white text-sm"
          >
            <option value="CROSS">Cross</option>
            <option value="ISOLATED">Isolated</option>
          </select>
        </div>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="block text-xs font-medium text-slate-400 mb-1">
            Take Profit %
          </label>
          <input
            type="number"
            step="0.1"
            min={0}
            value={
              formData.strategy_config.default_tp_pct ||
              ''
            }
            onChange={(e) =>
              setFormData({
                ...formData,
                strategy_config: {
                  ...formData.strategy_config,
                  default_tp_pct:
                    parseFloat(e.target.value) ||
                    undefined,
                },
              })
            }
            className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white text-sm"
            placeholder="e.g. 5.0"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-400 mb-1">
            Stop Loss %
          </label>
          <input
            type="number"
            step="0.1"
            min={0}
            value={
              formData.strategy_config.default_sl_pct ||
              ''
            }
            onChange={(e) =>
              setFormData({
                ...formData,
                strategy_config: {
                  ...formData.strategy_config,
                  default_sl_pct:
                    parseFloat(e.target.value) ||
                    undefined,
                },
              })
            }
            className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white text-sm"
            placeholder="e.g. 3.0"
          />
        </div>
      </div>
      <div>
        <label className="block text-xs font-medium text-slate-400 mb-1">
          Direction
        </label>
        <select
          value={
            formData.strategy_config.direction ||
            'long_only'
          }
          onChange={(e) =>
            setFormData({
              ...formData,
              strategy_config: {
                ...formData.strategy_config,
                direction: e.target.value,
              },
            })
          }
          className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white text-sm"
        >
          <option value="long_only">Long Only</option>
          <option value="short_only">
            Short Only
          </option>
          <option value="both">
            Both (Long + Short)
          </option>
        </select>
      </div>
    </div>
  )
}

export function StrategySelectionSection({
  formData,
  strategies,
  selectedStrategy,
  handleStrategyChange,
}: {
  formData: BotFormData
  strategies: StrategyDefinition[]
  selectedStrategy: StrategyDefinition | undefined
  handleStrategyChange: (strategyType: string) => void
}) {
  return (
    <div className="border-b border-slate-700 pb-6">
      <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="text-blue-400">3.</span>{' '}
        Strategy
      </h3>
      <div>
        <label className="block text-sm font-medium mb-2">
          Trading Strategy *
        </label>
        <select
          value={formData.strategy_type}
          onChange={(e) =>
            handleStrategyChange(e.target.value)
          }
          className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white"
          required
        >
          <option value="">Select a strategy...</option>
          {strategies.map(
            (strategy: StrategyDefinition) => (
              <option
                key={strategy.id}
                value={strategy.id}
              >
                {strategy.name}
              </option>
            )
          )}
        </select>
        {selectedStrategy && (
          <p className="text-sm text-slate-400 mt-2">
            {selectedStrategy.description}
          </p>
        )}
      </div>
    </div>
  )
}

export function MarketFilterButtons({
  TRADING_PAIRS,
  formData,
  setFormData,
  isMarketLocked,
  selectedMarket,
}: {
  TRADING_PAIRS: TradingPair[]
  formData: BotFormData
  setFormData: (data: BotFormData) => void
  isMarketLocked: boolean
  selectedMarket: string | null
}) {
  return (
    <div className="flex flex-wrap gap-2 mb-3 px-1">
      {['BTC', 'USD', 'USDC', 'USDT', 'ETH'].map((market) => {
        const marketPairs = TRADING_PAIRS.filter(
          (p) => p.group === market
        ).map((p) => p.value)
        if (marketPairs.length === 0) return null
        const isDisabled =
          isMarketLocked && selectedMarket !== market

        return (
          <button
            key={market}
            type="button"
            onClick={() => {
              const defaultPair = market === 'BTC' ? 'ETH-BTC' : `BTC-${market}`
              setFormData({
                ...formData,
                product_ids: marketPairs,
                product_id:
                  marketPairs[0] || defaultPair,
              })
            }}
            disabled={isDisabled}
            className={`px-3 py-1.5 text-xs font-medium rounded border ${
              isDisabled
                ? 'bg-slate-800 text-slate-500 border-slate-700 cursor-not-allowed opacity-50'
                : 'bg-slate-700 hover:bg-slate-600 text-slate-300 border-slate-600'
            }`}
          >
            {market} All
          </button>
        )
      })}
    </div>
  )
}

export function PairList({
  TRADING_PAIRS,
  formData,
  isMarketLocked,
  selectedMarket,
  handlePairToggle,
  coinCategoryData,
  softBlockData,
}: {
  TRADING_PAIRS: TradingPair[]
  formData: BotFormData
  isMarketLocked: boolean
  selectedMarket: string | null
  handlePairToggle: (
    pairValue: string,
    isChecked: boolean
  ) => void
  coinCategoryData: import('../hooks/useBotForm').CoinCategoryData
  softBlockData?: SoftBlockSelectorData
}) {
  return (
    <div className="border border-slate-600 border-t-0 rounded-b bg-slate-700 p-3 max-h-72 overflow-y-auto">
      {['BTC', 'USD', 'USDC', 'USDT', 'ETH'].map((group) => {
        const groupPairs = TRADING_PAIRS.filter(
          (p) => p.group === group
        )
        if (groupPairs.length === 0) return null
        const isGroupHidden =
          isMarketLocked && selectedMarket !== group
        if (isGroupHidden) return null

        return (
          <div key={group} className="mb-3 last:mb-0">
            <div className="text-xs font-medium text-slate-400 mb-1.5">
              {group} Pairs
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-1">
              {groupPairs.map((pair) => {
                const isChecked =
                  formData.product_ids.includes(
                    pair.value
                  )
                // Advisory soft-block shade: same subtle loss-hue tint as
                // the PnL chart bars, with the same reason tooltip. The
                // pair stays selectable — the backend gate enforces.
                const softBlocked = softBlockData?.blockedByPair[pair.value]
                const softBlockTitle = softBlocked
                  ? softBlockReason(
                      {
                        product_id: pair.value,
                        pnl_usd: softBlocked.pnlUsd,
                        rank: softBlocked.rank,
                        blocked: true,
                      },
                      softBlockData?.rankedCount ?? 0,
                      softBlockData?.windowDays ?? 30,
                    )
                  : undefined
                return (
                  <label
                    key={pair.value}
                    title={softBlockTitle}
                    className={`flex items-center space-x-2 px-2 py-1 rounded text-sm cursor-pointer hover:bg-slate-600${
                      softBlocked ? ' bg-red-500/10' : ''
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={isChecked}
                      onChange={(e) =>
                        handlePairToggle(
                          pair.value,
                          e.target.checked
                        )
                      }
                      className="rounded border-slate-500"
                    />
                    <CategoryBadge
                      pairId={pair.value}
                      coinCategoryData={
                        coinCategoryData
                      }
                    />
                    <span className="text-xs">
                      {pair.label}
                    </span>
                  </label>
                )
              })}
            </div>
          </div>
        )
      })}
    </div>
  )
}

export function MonitoringSection({
  formData,
  setFormData,
  isNewBot = false,
}: {
  formData: BotFormData
  isNewBot?: boolean
  setFormData: (data: BotFormData) => void
}) {
  return (
    <div className="border-b border-slate-700 pb-6">
      <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="text-blue-400">5.</span>{' '}
        Monitoring & Timing
      </h3>
      <div className="rounded-lg border border-slate-600 bg-slate-900/40 p-4 mb-4">
        <label className="flex items-center justify-between gap-4 cursor-pointer">
          <span className="text-sm font-medium text-white">Use streaming when supported</span>
          <input
            type="checkbox"
            role="switch"
            checked={formData.strategy_config.streaming_enabled ?? isNewBot}
            onChange={(event) => setFormData({
              ...formData,
              strategy_config: {
                ...formData.strategy_config,
                streaming_enabled: event.target.checked,
              },
            })}
            aria-describedby="streaming-help"
            className="peer sr-only"
          />
          <span
            aria-hidden="true"
            className="relative h-6 w-11 shrink-0 rounded-full bg-slate-600 transition-colors
              peer-checked:bg-blue-600 peer-focus-visible:ring-2 peer-focus-visible:ring-blue-300
              after:absolute after:left-1 after:top-1 after:h-4 after:w-4 after:rounded-full
              after:bg-white after:transition-transform peer-checked:after:translate-x-5"
          />
        </label>
        <p id="streaming-help" className="text-xs text-slate-400 mt-2 leading-relaxed">
          Use live market updates to check entry conditions after the required candles close.
          Supported Coinbase spot and paper bots can use this mode
          when streaming is enabled on the server.
          Unsupported exchanges or conditions use polling. Turn off to use scheduled polling.
          Streaming pauses new entries while its connection or candle history recovers.
          Existing deals stay managed.
        </p>
        {!isNewBot && formData.strategy_config.streaming_enabled === undefined && (
          <p className="text-xs text-amber-300 mt-2">
            No preference saved. Existing server enrollment applies until you choose a setting.
          </p>
        )}
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className="block text-sm font-medium text-slate-300 mb-2">
            AI Analysis Interval (seconds)
          </label>
          <input
            type="number"
            step="60"
            min="60"
            max="3600"
            value={
              formData.check_interval_seconds ===
                undefined ||
              formData.check_interval_seconds === null
                ? ''
                : formData.check_interval_seconds
            }
            onChange={(e) => {
              const val = e.target.value
              setFormData({
                ...formData,
                check_interval_seconds:
                  val === ''
                    ? undefined
                    : parseInt(val),
              })
            }}
            onBlur={(e) => {
              if (
                e.target.value === '' ||
                isNaN(parseInt(e.target.value))
              ) {
                setFormData({
                  ...formData,
                  check_interval_seconds: 300,
                })
              }
            }}
            className="w-full rounded border border-slate-600 bg-slate-700 px-3 py-2 text-white font-mono text-sm"
            placeholder="300"
          />
          <p className="text-xs text-slate-400 mt-1.5">
            How often to run AI analysis (technical
            checks use candle interval)
            <br />
            <span className="text-slate-500">
              Default: 300s (5 min) | Gemini: 1800s (30
              min)
            </span>
          </p>
        </div>
      </div>
    </div>
  )
}

export function ValidationErrorsPanel({
  errors,
}: {
  errors: ValidationError[]
}) {
  return (
    <div className="bg-red-900/40 border-2 border-red-600 rounded-lg p-4 mb-4">
      <div className="flex items-start gap-3">
        <div className="text-red-500 text-2xl flex-shrink-0">
          {/* Block icon */}
          &#128683;
        </div>
        <div className="flex-1">
          <div className="font-bold text-red-300 mb-2 text-lg">
            Cannot Save - Order Size Below Exchange
            Minimum
          </div>
          <div className="text-sm text-red-200/90 mb-3">
            Your configured order percentages result in
            order sizes below the exchange minimum.
            Increase the percentages or add more funds to
            your account.
          </div>
          <div className="space-y-2">
            {errors.map((error, idx) => (
              <div
                key={idx}
                className="bg-red-900/30 rounded p-3 border border-red-600/50"
              >
                <div className="font-medium text-red-300 mb-1">
                  {error.field === 'base_order_value'
                    ? 'Base Order Value'
                    : 'DCA Order Value'}
                </div>
                <div className="text-xs text-red-200/80">
                  {error.message}
                </div>
              </div>
            ))}
          </div>
          <div className="text-sm text-red-200 mt-3 font-medium">
            Save is disabled until this is resolved.
          </div>
        </div>
      </div>
    </div>
  )
}

export function ValidationWarningsPanel({
  warnings,
}: {
  warnings: ValidationWarning[]
}) {
  return (
    <div className="bg-yellow-900/30 border border-yellow-700 rounded-lg p-4 mb-4">
      <div className="flex items-start gap-3">
        <div className="text-yellow-500 text-xl flex-shrink-0">
          {/* Warning icon */}
          &#9888;&#65039;
        </div>
        <div className="flex-1">
          <div className="font-semibold text-yellow-300 mb-2">
            Minimum Order Size Warning
          </div>
          <div className="text-sm text-yellow-200/90 mb-3">
            The following products may fail to execute
            orders because your configured budget
            percentage is below the exchange minimum
            order size:
          </div>
          <div className="space-y-2">
            {warnings.map((warning, idx) => (
              <div
                key={idx}
                className="bg-yellow-900/20 rounded p-3 border border-yellow-700/50"
              >
                <div className="font-medium text-yellow-300 mb-1">
                  {warning.product_id}
                </div>
                <div className="text-xs text-yellow-200/80 space-y-1">
                  <div>
                    Current budget:{' '}
                    <span className="font-mono text-red-400">
                      {warning.current_pct.toFixed(2)}%
                    </span>
                  </div>
                  <div>
                    Suggested minimum:{' '}
                    <span className="font-mono text-green-400">
                      {warning.suggested_minimum_pct.toFixed(
                        2
                      )}
                      %
                    </span>
                  </div>
                </div>
              </div>
            ))}
          </div>
          <div className="text-xs text-yellow-200/70 mt-3">
            You can still create this bot, but orders may
            fail until you increase the budget percentage
            or add more funds.
          </div>
        </div>
      </div>
    </div>
  )
}

export function FormActions({
  readOnly,
  editingBot,
  createBot,
  updateBot,
  validationErrors,
  setShowModal,
  resetForm,
  speculativeBlock,
}: {
  readOnly: boolean
  editingBot: Bot | null
  createBot: MutationLike<BotCreate>
  updateBot: MutationLike<{ id: number; data: Partial<BotCreate> }>
  validationErrors: ValidationError[]
  setShowModal: (show: boolean) => void
  resetForm: () => void
  speculativeBlock: BlockingState
}) {
  const hardBlocked = validationErrors.length > 0 || speculativeBlock.blocked
  return (
    <div className="flex flex-wrap items-center justify-end gap-3 pt-4 border-t border-slate-700">
      {!readOnly && speculativeBlock.blocked && speculativeBlock.reason && (
        <span className="text-xs text-amber-300 mr-auto max-w-md">
          {speculativeBlock.reason}
        </span>
      )}
      {readOnly ? (
        <button
          type="submit"
          className="px-4 py-2 rounded bg-slate-600 hover:bg-slate-500 transition-colors"
        >
          Close
        </button>
      ) : (
        <>
          <button
            type="button"
            onClick={() => {
              setShowModal(false)
              resetForm()
            }}
            className="px-4 py-2 rounded border border-slate-600 hover:bg-slate-700 transition-colors"
          >
            Cancel
          </button>
          <button
            type="submit"
            className={`px-4 py-2 rounded transition-colors ${
              hardBlocked
                ? 'bg-slate-600 cursor-not-allowed opacity-50'
                : 'bg-blue-600 hover:bg-blue-700'
            }`}
            disabled={
              createBot.isPending ||
              updateBot.isPending ||
              hardBlocked
            }
          >
            {createBot.isPending || updateBot.isPending
              ? 'Saving...'
              : validationErrors.length > 0
                ? 'Fix Errors First'
                : speculativeBlock.blocked
                  ? 'Resolve Warnings'
                  : editingBot
                    ? 'Update Bot'
                    : 'Create Bot'}
          </button>
        </>
      )}
    </div>
  )
}
