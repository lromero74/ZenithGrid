import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useNotifications } from '../../../contexts/NotificationContext'
import type { Bot, StrategyParameter, StrategyDefinition, BotCreate, MutationLike } from '../../../types'
import { blacklistApi, BlacklistEntry, type BotTemplate } from '../../../services/api'
import type {
  BotFormData,
  ValidationError,
  TradingPair,
} from '../../../components/bots'
import { resolveBaseCategory } from '../../../components/bots'
import { findEmptyCustomSoOrder } from '../../../components/trading/DCABudgetConfigForm.helpers'
import { fetchSoftBlockState } from '../../../components/trading/softBlock'

interface UseBotFormProps {
  showModal: boolean
  formData: BotFormData
  setFormData: (data: BotFormData) => void
  editingBot: Bot | null
  templates: BotTemplate[]
  strategies: StrategyDefinition[]
  TRADING_PAIRS: TradingPair[]
  validationErrors: ValidationError[]
  selectedAccount: {
    id: number
    name: string
    type?: string
    chain_id?: number
  } | null
  createBot: MutationLike<BotCreate>
  updateBot: MutationLike<{ id: number; data: BotCreate }>
}

interface CoinCategoryData {
  coinCategories: Record<string, string>
  categoryCounts: Record<string, number>
  overriddenCoins: Set<string>
  // True once the category fetch has landed. Before that every pair
  // resolves to APPROVED, so per-category counts are misleading and
  // must not drive hide/show decisions.
  categoriesLoaded: boolean
  // Coins per category in the bot's universe: checked pairs when any are
  // selected, market-group context when nothing is checked yet (null when
  // the modal is hidden — there the global totals are the right context).
  marketCategoryCounts: Record<string, number> | null
}

export interface SoftBlockSelectorData {
  enabled: boolean
  n: number
  windowDays: number
  accountId: number | null
  rankedCount: number
  blockedByPair: Record<string, { rank: number; pnlUsd: number }>
}

const EMPTY_SOFT_BLOCK: SoftBlockSelectorData = {
  enabled: false,
  n: 0,
  windowDays: 30,
  accountId: null,
  rankedCount: 0,
  blockedByPair: {},
}

export function useBotForm({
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
}: UseBotFormProps) {
  const { addToast } = useNotifications()

  // Coin category state
  const [coinCategories, setCoinCategories] =
    useState<Record<string, string>>({})
  const [categoryCounts, setCategoryCounts] =
    useState<Record<string, number>>({
      APPROVED: 0,
      BORDERLINE: 0,
      QUESTIONABLE: 0,
      MEME: 0,
      BLACKLISTED: 0,
      DELIST_RISK: 0,
    })
  const [overriddenCoins, setOverriddenCoins] =
    useState<Set<string>>(new Set())
  const [categoriesLoaded, setCategoriesLoaded] =
    useState(false)

  // Fetch blacklist/category data for badges and counts
  useEffect(() => {
    const fetchCategories = async () => {
      try {
        const blacklist = await blacklistApi.getAll(selectedAccount?.id)
        const categoryMap: Record<string, string> = {}
        const overridden = new Set<string>()
        const counts: Record<string, number> = {
          APPROVED: 0,
          BORDERLINE: 0,
          QUESTIONABLE: 0,
          MEME: 0,
          BLACKLISTED: 0,
          DELIST_RISK: 0,
        }

        blacklist.forEach((entry: BlacklistEntry) => {
          const reason = entry.reason || ''
          let globalCategory = 'BLACKLISTED'

          if (reason.startsWith('[APPROVED]'))
            globalCategory = 'APPROVED'
          else if (reason.startsWith('[BORDERLINE]'))
            globalCategory = 'BORDERLINE'
          else if (reason.startsWith('[QUESTIONABLE]'))
            globalCategory = 'QUESTIONABLE'
          else if (reason.startsWith('[MEME]'))
            globalCategory = 'MEME'
          else if (reason.startsWith('[DELIST_RISK]'))
            globalCategory = 'DELIST_RISK'

          const effectiveCategory =
            entry.user_override_category || globalCategory
          categoryMap[entry.symbol] = effectiveCategory

          if (entry.user_override_category) {
            overridden.add(entry.symbol)
          }

          counts[effectiveCategory]++
        })

        setCoinCategories(categoryMap)
        setCategoryCounts(counts)
        setOverriddenCoins(overridden)
        setCategoriesLoaded(true)
      } catch (err) {
        console.error('Failed to load coin categories:', err)
      }
    }

    if (showModal) {
      fetchCategories()
    }
  }, [showModal, selectedAccount?.id])

  // Soft-block losers for the pair list: advisory shade only, the backend
  // gate enforces. Same account scope as the bot being edited.
  const [softBlockData, setSoftBlockData] = useState<SoftBlockSelectorData>(EMPTY_SOFT_BLOCK)
  useEffect(() => {
    const accountId = selectedAccount?.id
    if (!showModal || accountId == null) {
      setSoftBlockData(EMPTY_SOFT_BLOCK)
      return
    }
    let cancelled = false
    const fetchSoftBlock = async () => {
      try {
        const state = await fetchSoftBlockState(accountId)
        if (cancelled) return
        // Displayed shade follows the backend `blocked` flags, not rank<=n.
        const blockedByPair: SoftBlockSelectorData['blockedByPair'] = {}
        if (state.enabled) {
          for (const p of state.pairs) {
            if (p.blocked) {
              blockedByPair[p.product_id] = { rank: p.rank, pnlUsd: p.pnl_usd }
            }
          }
        }
        setSoftBlockData({
          enabled: state.enabled,
          n: state.n,
          windowDays: state.window_days,
          accountId: state.account_id,
          rankedCount: state.pairs.length,
          blockedByPair,
        })
      } catch (err) {
        if (!cancelled) {
          console.error('Failed to load soft-block state:', err)
          setSoftBlockData({ ...EMPTY_SOFT_BLOCK, accountId })
        }
      }
    }
    fetchSoftBlock()
    return () => { cancelled = true }
  }, [showModal, selectedAccount?.id])

  // Calculate the suggested upper bound for concurrent deals. This is simply
  // the number of selected coins whose category is allowed. The
  // max_simultaneous_same_pair setting is intentionally NOT multiplied here —
  // it only gives the engine permission to open additional deals on the same
  // coin when other coins aren't meeting entry conditions.
  const effectiveMaxDeals = useMemo(() => {
    if (!showModal) return 1

    const allowedCategories = formData.strategy_config?.allowed_categories || ['APPROVED', 'BORDERLINE']

    // If specific pairs are selected, count them (filtered by category)
    if (formData.product_ids.length > 0) {
      const effectivePairs = formData.product_ids.filter(pairId => {
        const category = resolveBaseCategory(coinCategories, pairId.split('-')[0])
        return allowedCategories.includes(category)
      })
      return effectivePairs.length || 1
    }

    // If no pairs selected, but market buttons are used ("BTC all", etc)
    // the sensible max is the count of ALL pairs in that market that match categories.
    const currentMarket = formData.product_id?.split('-')[1] || 'BTC'
    const potentialPairs = TRADING_PAIRS.filter(p => {
      if (p.group !== currentMarket) return false
      return allowedCategories.includes(resolveBaseCategory(coinCategories, p.base))
    })

    return potentialPairs.length || 1
  }, [showModal, formData.product_ids, formData.product_id, formData.strategy_config?.allowed_categories, coinCategories, TRADING_PAIRS])

  // Keep a ref to the latest formData so the auto-correct effect can read it
  // without subscribing to every formData change (avoids cascading renders).
  const formDataRef = useRef(formData)
  formDataRef.current = formData

  // The auto-correct effect silently rewrote the saved max_concurrent_deals
  // down to the number of selected pairs, causing the bots table (which shows
  // the saved value) and the edit modal to disagree. Removed — the configured
  // max is authoritative; the pair count is only a suggested effective maximum.

  const loadTemplate = useCallback((templateId: number) => {
    const template = templates.find((t: BotTemplate) => t.id === templateId)
    if (!template) return

    setFormData({
      name: `${template.name} (Copy)`,
      description: template.description || '',
      market_type: template.market_type || 'spot',
      strategy_type: template.strategy_type || "",
      product_id: template.product_ids?.[0] || 'ETH-BTC',
      product_ids: template.product_ids || [],
      split_budget_across_pairs:
        template.split_budget_across_pairs || false,
      reserved_btc_balance:
        template.reserved_btc_balance || 0,
      reserved_usd_balance:
        template.reserved_usd_balance || 0,
      budget_percentage: template.budget_percentage || 0,
      check_interval_seconds:
        template.check_interval_seconds || 300,
      strategy_config: template.strategy_config || {},
      exchange_type: template.exchange_type || 'cex',
    })
  }, [templates, setFormData])

  const handleStrategyChange = useCallback(
    (strategyType: string) => {
      const strategy = strategies.find(
        (s) => s.id === strategyType
      )
      if (!strategy) return

      const config: Record<string, unknown> = {
        ...(formData.strategy_config.streaming_enabled !== undefined
          ? { streaming_enabled: formData.strategy_config.streaming_enabled } : {}),
      }
      strategy.parameters.forEach(
        (param: StrategyParameter) => {
          config[param.name] = param.default
        }
      )

      setFormData({
        ...formData,
        strategy_type: strategyType,
        strategy_config: config,
      })
    },
    [strategies, formData, setFormData]
  )

  const handleParamChange = useCallback(
    (paramName: string, value: unknown) => {
      const updates: Record<string, unknown> = {
        [paramName]: value,
      }

      // When max_concurrent_deals changes, cap
      // max_simultaneous_same_pair
      if (paramName === 'max_concurrent_deals') {
        const maxSim =
          formData.strategy_config
            .max_simultaneous_same_pair || 1
        if (maxSim > (value as number)) {
          updates.max_simultaneous_same_pair = value
        }
      }
      // When max_simultaneous_same_pair changes, cap at
      // max_concurrent_deals
      if (paramName === 'max_simultaneous_same_pair') {
        const maxDeals =
          formData.strategy_config.max_concurrent_deals || 1
        if ((value as number) > maxDeals) {
          updates.max_simultaneous_same_pair = maxDeals
        }
      }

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

  const handleSubmit = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault()

      if (validationErrors.length > 0) {
        addToast({
          type: 'error',
          title: 'Validation Error',
          message:
            'Order values are below exchange minimum. ' +
            'Increase percentage values or fund your account.',
        })
        return
      }

      // Per-safety-order custom mode with no conditions will never fill —
      // hard-block Save until it has conditions (or the toggle is turned off).
      const emptyCustomSo = findEmptyCustomSoOrder(formData.strategy_config)
      if (emptyCustomSo != null) {
        addToast({
          type: 'error',
          title: 'Safety Order Conditions',
          message:
            `SO${emptyCustomSo} has no conditions — it will never fill. ` +
            'Add conditions or turn off per-order customization.',
        })
        return
      }

      if (!selectedAccount?.id && !editingBot) {
        addToast({
          type: 'error',
          title: 'No Account',
          message:
            'Please select an account before creating a bot',
        })
        return
      }

      if (formData.product_ids.length === 0) {
        addToast({
          type: 'error',
          title: 'No Pair Selected',
          message:
            'Please select at least one trading pair',
        })
        return
      }

      // The backend 400s on BLACKLISTED in allowed_categories, so legacy
      // configs carrying it are sanitized before save (create and update).
      const rawStrategyConfig = formData.strategy_config || {}
      const rawAllowedCategories = rawStrategyConfig.allowed_categories
      const strategyConfig = rawAllowedCategories?.includes('BLACKLISTED')
        ? {
            ...rawStrategyConfig,
            allowed_categories: rawAllowedCategories.filter(
              (c: string) => c !== 'BLACKLISTED',
            ),
          }
        : rawStrategyConfig

      const check_interval_seconds =
        formData.check_interval_seconds ?? 300
      const reserved_btc_balance =
        formData.reserved_btc_balance ?? 0
      const reserved_usd_balance =
        formData.reserved_usd_balance ?? 0
      const budget_percentage =
        formData.budget_percentage ?? 0

      const botData: BotCreate = {
        name: formData.name,
        description: formData.description || undefined,
        account_id:
          selectedAccount?.id ?? editingBot?.account_id,
        market_type: formData.market_type || 'spot',
        strategy_type: formData.strategy_type,
        product_id: formData.product_ids[0],
        product_ids: formData.product_ids,
        split_budget_across_pairs:
          formData.split_budget_across_pairs,
        reserved_btc_balance,
        reserved_usd_balance,
        budget_percentage,
        check_interval_seconds,
        strategy_config: editingBot ? strategyConfig : {
          streaming_enabled: true,
          ...strategyConfig,
        },
        exchange_type: formData.exchange_type,
        chain_id: formData.chain_id,
        dex_router: formData.dex_router,
        wallet_private_key: formData.wallet_private_key,
        rpc_url: formData.rpc_url,
      }

      if (editingBot) {
        updateBot.mutate({
          id: editingBot.id,
          data: botData,
        })
      } else {
        createBot.mutate(botData)
      }
    },
    [
      formData,
      validationErrors,
      selectedAccount,
      editingBot,
      createBot,
      updateBot,
      addToast,
    ]
  )

  // Coins per category for the card counts. The checked pair list IS the
  // bot's universe — x-ALL bulk-fills product_ids, and hand-picks are
  // explicit — so count checked pairs first. Only when nothing is checked
  // yet fall back to the market group as choosing context. Distinct coins
  // in fallback (not pairs); checked pairs are unique by definition.
  const marketCategoryCounts = useMemo(() => {
    if (!showModal) return null

    const counts: Record<string, number> = {}
    if (formData.product_ids.length > 0) {
      for (const pairId of formData.product_ids) {
        const category = resolveBaseCategory(coinCategories, pairId.split('-')[0])
        counts[category] = (counts[category] || 0) + 1
      }
      return counts
    }

    const currentMarket = formData.product_id?.split('-')[1] || 'BTC'
    const seen = new Set<string>()
    for (const p of TRADING_PAIRS) {
      if (p.group !== currentMarket || seen.has(p.base)) continue
      seen.add(p.base)
      const category = resolveBaseCategory(coinCategories, p.base)
      counts[category] = (counts[category] || 0) + 1
    }
    return counts
  }, [showModal, formData.product_ids, formData.product_id, coinCategories, TRADING_PAIRS])

  const coinCategoryData: CoinCategoryData = {
    coinCategories,
    categoryCounts,
    overriddenCoins,
    categoriesLoaded,
    marketCategoryCounts,
  }

  return {
    coinCategoryData,
    softBlockData,
    effectiveMaxDeals,
    loadTemplate,
    handleStrategyChange,
    handleParamChange,
    handleSubmit,
  }
}

export type { CoinCategoryData }
