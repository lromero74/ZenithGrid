import { useMemo, useState, useCallback } from 'react'
import type { Bot, BotCreate, StrategyDefinition, AggregateValue, MutationLike } from '../../../types'
import type { BotTemplate } from '../../../services/api'
import DexConfigSection from '../../../components/trading/DexConfigSection'
import type {
  BotFormData,
  ValidationWarning,
  ValidationError,
  TradingPair,
} from '../../../components/bots'
import type { RebalanceStatus } from '../../../services/api'
import { useBotForm } from '../hooks/useBotForm'
import { StrategyConfigSection } from './StrategyConfigSection'
import { CoinCategorySelector } from './CoinCategorySelector'
import { BudgetSection } from './BudgetSection'
import {
  SpeculativePresetPanel,
  type BlockingState,
} from './SpeculativePresetPanel'
import { useAccount } from '../../../contexts/AccountContext'
import StrategyPreview from '../../../components/bots/StrategyPreview'
import {
  TemplateSelector,
  BasicInfoSection,
  MarketTypeSection,
  StrategySelectionSection,
  MarketFilterButtons,
  PairList,
  MonitoringSection,
  ValidationErrorsPanel,
  ValidationWarningsPanel,
  FormActions,
} from './BotFormModalSections'

interface BotFormModalProps {
  showModal: boolean
  setShowModal: (show: boolean) => void
  editingBot: Bot | null
  formData: BotFormData
  setFormData: (data: BotFormData) => void
  templates: BotTemplate[]
  strategies: StrategyDefinition[]
  TRADING_PAIRS: TradingPair[]
  selectedStrategy: StrategyDefinition | undefined
  validationWarnings: ValidationWarning[]
  validationErrors: ValidationError[]
  selectedAccount: {
    id: number
    name: string
    type?: string
    chain_id?: number
    is_paper_trading?: boolean
  } | null
  createBot: MutationLike<BotCreate>
  updateBot: MutationLike<{ id: number; data: Partial<BotCreate> }>
  resetForm: () => void
  aggregateData?: AggregateValue
  rebalanceStatus?: RebalanceStatus
  readOnly?: boolean
  readOnlyTitle?: string
}

export function BotFormModal({
  showModal,
  setShowModal,
  editingBot,
  formData,
  setFormData,
  templates,
  strategies,
  TRADING_PAIRS,
  selectedStrategy,
  validationWarnings,
  validationErrors,
  selectedAccount,
  createBot,
  updateBot,
  resetForm,
  aggregateData,
  rebalanceStatus,
  readOnly = false,
  readOnlyTitle,
}: BotFormModalProps) {
  const {
    coinCategoryData,
    softBlockData,
    effectiveMaxDeals,
    loadTemplate,
    handleStrategyChange,
    handleParamChange,
    handleSubmit,
  } = useBotForm({
    showModal,
    formData,
    setFormData,
    editingBot,
    templates,
    strategies,
    TRADING_PAIRS,
    validationErrors,
    selectedAccount,
    createBot,
    updateBot,
  })

  // Speculative preset — block save until the guardrails are satisfied.
  // Pulls the account's allocation pct from the context so the panel can
  // show an actionable copy when the bucket is not configured.
  const { getAccountById } = useAccount()
  const fullSelectedAccount = selectedAccount ? getAccountById(selectedAccount.id) : undefined
  const [speculativeBlock, setSpeculativeBlock] = useState<BlockingState>({
    blocked: false,
    reason: null,
  })
  const handleSpeculativeBlockingChange = useCallback((state: BlockingState) => {
    setSpeculativeBlock((prev) =>
      prev.blocked === state.blocked && prev.reason === state.reason ? prev : state
    )
  }, [])
  const handleSpeculativePresetChange = useCallback(
    (updates: Record<string, unknown>) => {
      setFormData({
        ...formData,
        strategy_config: {
          ...formData.strategy_config,
          ...updates,
        },
      })
    },
    [formData, setFormData]
  )

  // Helper: get market from pair ID (e.g., "ETH-BTC" -> "BTC")
  const getMarket = (pairId: string) => pairId.split('-')[1]

  // Detect the primary selected market based on existing selections
  const selectedMarket = useMemo(() => {
    if (formData.product_ids.length === 0) return null
    // Use frequency map to find the most common quote currency
    const counts: Record<string, number> = {}
    formData.product_ids.forEach(id => {
      const m = getMarket(id)
      counts[m] = (counts[m] || 0) + 1
    })
    return Object.entries(counts).sort((a, b) => b[1] - a[1])[0][0]
  }, [formData.product_ids])

  if (!showModal) return null

  const isMarketLocked = formData.product_ids.length >= 2

  const handlePairToggle = (
    pairValue: string,
    isChecked: boolean
  ) => {
    const pairMarket = getMarket(pairValue)

    if (isChecked) {
      if (!selectedMarket) {
        setFormData({
          ...formData,
          product_ids: [pairValue],
          product_id: pairValue,
        })
      } else if (pairMarket === selectedMarket) {
        setFormData({
          ...formData,
          product_ids: [
            ...formData.product_ids,
            pairValue,
          ],
          product_id:
            formData.product_ids[0] || pairValue,
        })
      } else {
        setFormData({
          ...formData,
          product_ids: [pairValue],
          product_id: pairValue,
        })
      }
    } else {
      const newIds = formData.product_ids.filter(
        (id) => id !== pairValue
      )
      setFormData({
        ...formData,
        product_ids: newIds,
        product_id: newIds[0] || 'ETH-BTC',
      })
    }
  }

  return (
    <div className="fixed inset-0 modal-viewport bg-black/50 flex items-center justify-center p-1 sm:p-4 z-[60]">
      <div
        className={`bg-slate-800 rounded-lg w-full max-h-[95vh] sm:max-h-[90vh] overflow-y-auto mx-1 sm:mx-auto ${
          formData.strategy_type === 'conditional_dca'
            ? 'max-w-[98vw] sm:max-w-6xl'
            : 'max-w-[98vw] sm:max-w-4xl'
        }`}
      >
        <div className="p-4 sm:p-6 border-b border-slate-700">
          <h3 className="text-xl font-bold">
            {readOnly
              ? readOnlyTitle || 'View Bot'
              : editingBot
                ? 'Edit Bot'
                : 'Create New Bot'}
          </h3>
          {readOnly && (
            <p className="text-xs text-violet-400 mt-1 flex items-center gap-1">
              <span>👁</span>
              Read-Only — shadow access
            </p>
          )}
        </div>

        <form
          onSubmit={
            readOnly
              ? (e) => {
                  e.preventDefault()
                  setShowModal(false)
                  resetForm()
                }
              : handleSubmit
          }
          className="p-3 sm:p-6 space-y-6"
        >
          <fieldset
            disabled={readOnly}
            className={readOnly ? 'opacity-80' : ''}
          >
            {/* Template Selector */}
            {!editingBot &&
              !readOnly &&
              templates.length > 0 && (
                <TemplateSelector
                  templates={templates}
                  loadTemplate={loadTemplate}
                />
              )}

            {/* SECTION 1: BASIC INFORMATION */}
            <BasicInfoSection
              formData={formData}
              setFormData={setFormData}
            />

            {/* SECTION 2: MARKET TYPE */}
            <MarketTypeSection
              formData={formData}
              setFormData={setFormData}
            />

            {/* SECTION: EXCHANGE CONFIGURATION */}
            <DexConfigSection
              config={{
                exchange_type: formData.exchange_type,
                chain_id: formData.chain_id,
                dex_router: formData.dex_router,
                wallet_private_key:
                  formData.wallet_private_key,
                rpc_url: formData.rpc_url,
              }}
              onChange={(dexConfig) =>
                setFormData({
                  ...formData,
                  ...dexConfig,
                })
              }
            />

            {/* SECTION 3: STRATEGY */}
            <StrategySelectionSection
              formData={formData}
              strategies={strategies}
              selectedStrategy={selectedStrategy}
              handleStrategyChange={handleStrategyChange}
            />

            {/* SECTION 4: MARKETS & TRADING PAIRS */}
            <div className="border-b border-slate-700 pb-6">
              <h3 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
                <span className="text-blue-400">4.</span>{' '}
                Markets & Trading Pairs
              </h3>

              <div>
                <label className="block text-sm font-medium mb-2">
                  Pairs
                </label>

                {/* Header with count and unselect all */}
                <div className="flex items-center justify-between mb-2 px-3 py-2 bg-slate-700 border border-slate-600 rounded-t">
                  <span className="text-sm text-slate-300">
                    {formData.product_ids.length} pairs
                    {selectedMarket && (
                      <span className="text-slate-400 ml-2">
                        ({selectedMarket} market)
                      </span>
                    )}
                  </span>
                  {formData.product_ids.length > 0 && (
                    <button
                      type="button"
                      onClick={() =>
                        setFormData({
                          ...formData,
                          product_ids: [],
                          product_id: 'ETH-BTC',
                        })
                      }
                      className="text-xs text-blue-400 hover:text-blue-300"
                    >
                      Unselect all (
                      {formData.product_ids.length})
                    </button>
                  )}
                </div>

                {/* Quick filter buttons */}
                <MarketFilterButtons
                  TRADING_PAIRS={TRADING_PAIRS}
                  formData={formData}
                  setFormData={setFormData}
                  isMarketLocked={isMarketLocked}
                  selectedMarket={selectedMarket}
                />

                {/* Pair list */}
                <PairList
                  TRADING_PAIRS={TRADING_PAIRS}
                  formData={formData}
                  isMarketLocked={isMarketLocked}
                  selectedMarket={selectedMarket}
                  handlePairToggle={handlePairToggle}
                  coinCategoryData={coinCategoryData}
                  softBlockData={softBlockData}
                />

                {/* Auto-add new pairs checkbox */}
                {formData.product_ids.length > 5 && (
                  <div className="mt-4 pt-4 border-t border-slate-600">
                    <label className="flex items-start gap-3 cursor-pointer group">
                      <input
                        type="checkbox"
                        checked={
                          formData.strategy_config
                            ?.auto_add_new_pairs || false
                        }
                        onChange={(e) => {
                          setFormData({
                            ...formData,
                            strategy_config: {
                              ...formData.strategy_config,
                              auto_add_new_pairs:
                                e.target.checked,
                            },
                          })
                        }}
                        className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-700 text-blue-600 focus:ring-2 focus:ring-blue-500 focus:ring-offset-0"
                      />
                      <div className="flex-1">
                        <span className="text-sm font-medium text-slate-300 group-hover:text-white transition-colors">
                          Auto-add new pairs
                        </span>
                        <p className="text-xs text-slate-400 mt-0.5">
                          Automatically add newly listed{' '}
                          {selectedMarket} pairs to this
                          bot daily. Delisted pairs are
                          always removed automatically.
                        </p>
                      </div>
                    </label>
                  </div>
                )}

                {/* Skip stable/pegged pairs checkbox */}
                <div className="mt-4 pt-4 border-t border-slate-600">
                  <label className="flex items-start gap-3 cursor-pointer group">
                    <input
                      type="checkbox"
                      checked={
                        formData.strategy_config
                          ?.skip_stable_pairs ?? true
                      }
                      onChange={(e) => {
                        setFormData({
                          ...formData,
                          strategy_config: {
                            ...formData.strategy_config,
                            skip_stable_pairs:
                              e.target.checked,
                          },
                        })
                      }}
                      className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-700 text-blue-600 focus:ring-2 focus:ring-blue-500 focus:ring-offset-0"
                    />
                    <div className="flex-1">
                      <span className="text-sm font-medium text-slate-300 group-hover:text-white transition-colors">
                        Skip stable/pegged pairs
                      </span>
                      <p className="text-xs text-slate-400 mt-0.5">
                        Exclude stablecoin pairs (USDC-USD,
                        DAI-USD) and wrapped token pairs
                        (WBTC-BTC, CBETH-ETH) that rarely
                        move in price.
                      </p>
                    </div>
                  </label>
                </div>

                {/* Coin Category Selector */}
                <CoinCategorySelector
                  formData={formData}
                  setFormData={setFormData}
                  coinCategoryData={coinCategoryData}
                />
              </div>
            </div>

            {/* SECTION 5: MONITORING & TIMING */}
            <MonitoringSection
              isNewBot={!editingBot}
              formData={formData}
              setFormData={setFormData}
            />

            {/* SECTION 6: BUDGET & RISK (non-AI only) */}
            {formData.strategy_type !==
              'ai_autonomous' && (
              <BudgetSection
                formData={formData}
                setFormData={setFormData}
                rebalancerLocked={formData.bot_rebalancer_enabled === true}
              />
            )}

            {/* SECTION 7: STRATEGY CONFIGURATION */}
            <StrategyConfigSection
              formData={formData}
              setFormData={setFormData}
              selectedStrategy={selectedStrategy}
              handleParamChange={handleParamChange}
              aggregateData={aggregateData}
              rebalanceStatus={rebalanceStatus}
              isPaperTrading={selectedAccount?.type === 'paper'}
              effectiveMaxDeals={effectiveMaxDeals}
              backendEffectiveCeiling={editingBot?.soft_ceiling_effective_max ?? null}
            />

            {/* SECTION 8: RISK PRESET (speculative bucket + warning) */}
            <SpeculativePresetPanel
              strategyConfig={formData.strategy_config || {}}
              onChange={handleSpeculativePresetChange}
              onBlockingStateChange={handleSpeculativeBlockingChange}
              accountId={selectedAccount?.id ?? null}
              accountSpeculativeAllocationPct={
                fullSelectedAccount?.speculative_allocation_pct ?? 0
              }
              strategyType={formData.strategy_type ?? null}
            />
          </fieldset>

          {/* Validation Errors */}
          {!readOnly && validationErrors.length > 0 && (
            <ValidationErrorsPanel
              errors={validationErrors}
            />
          )}

          {/* Overallocation Warning */}
          {!readOnly && (formData.budget_percentage || 0) > 100 && (
            <div className="bg-yellow-900/30 border border-yellow-700 rounded-lg p-4 mb-4">
              <div className="flex items-start gap-3">
                <div className="text-yellow-500 text-xl flex-shrink-0">
                  ⚠️
                </div>
                <div className="flex-1">
                  <div className="font-semibold text-yellow-300 mb-1">
                    Intentional Over-Allocation
                  </div>
                  <div className="text-sm text-yellow-200/90">
                    Your budget is set to <span className="font-bold text-yellow-400">{formData.budget_percentage}%</span>. 
                    This bot is configured to use more capital than is available in your total portfolio. 
                    This is allowed, but ensure you understand the risk of insufficient funds during high market activity.
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Validation Warnings */}
          {!readOnly &&
            validationWarnings.length > 0 && (
              <ValidationWarningsPanel
                warnings={validationWarnings}
              />
            )}

          {/* Strategy Preview — backtest the current config before enabling */}
          {!readOnly && (
            <StrategyPreview
              strategyType={formData.strategy_type}
              strategyConfig={formData.strategy_config}
              productId={formData.product_ids[0]}
              accountId={selectedAccount?.id}
            />
          )}

          {/* Actions */}
          <FormActions
            readOnly={readOnly}
            editingBot={editingBot}
            createBot={createBot}
            updateBot={updateBot}
            validationErrors={validationErrors}
            setShowModal={setShowModal}
            resetForm={resetForm}
            speculativeBlock={speculativeBlock}
          />
        </form>
      </div>
    </div>
  )
}
