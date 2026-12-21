import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAccountPortfolio } from '../../../hooks/useAccountPortfolio'
import { botsApi, templatesApi, accountApi, rebalanceApi, api } from '../../../services/api'
import { convertProductsToTradingPairs, DEFAULT_TRADING_PAIRS, type TradingPair } from '../../../components/bots'
import { TimeRange } from '../../../components/trading/PnLChart'

interface UseBotsDataProps {
  selectedAccount: { id: number } | null
  selectedAccountId?: number | null
  projectionTimeframe: TimeRange
}

export function useBotsData({ selectedAccount, selectedAccountId, projectionTimeframe }: UseBotsDataProps) {
  // Fetch bots scoped to the selected account (server-side filtering).
  // Falls back to fetching all if no account is selected.
  const accountId = selectedAccountId === undefined ? selectedAccount?.id : selectedAccountId
  const { data: bots = [], isLoading: botsLoading, isFetching: botsFetching } = useQuery({
    queryKey: ['bots', accountId, projectionTimeframe],
    queryFn: () => botsApi.getAll(projectionTimeframe, accountId ?? undefined),
    enabled: accountId != null,
    refetchInterval: 30000, // Refetch every 30 seconds (reduced from 5 seconds)
    // Keep showing previous data while fetching a new timeframe for the SAME
    // account only — on an account switch the previous account's bots must
    // never render as the new account's (cross-account contamination, same
    // guard as useAccountValueSummary).
    placeholderData: (previousData, previousQuery) =>
      previousQuery?.queryKey[1] === accountId ? previousData : undefined,
  })

  // Fetch available strategies
  const { data: strategies = [] } = useQuery({
    queryKey: ['strategies'],
    queryFn: botsApi.getStrategies,
  })

  // Portfolio data for percentage calculations — shared cache entry with the
  // other pages (one 60s poll app-wide instead of one per page)
  const { data: portfolio, isLoading: portfolioLoading } =
    useAccountPortfolio(accountId)

  // Fetch aggregate BTC/USD values for minimum percentage validation.
  // Scoped to the selected account so a multi-account user sees that account's
  // budget buckets (not the default first-CEX account's) — keyed by account so
  // it refetches on account switch.
  const { data: aggregateData } = useQuery({
    queryKey: ['aggregate-value', accountId],
    queryFn: () => accountApi.getAggregateValue(accountId!),
    enabled: accountId != null,
    refetchInterval: 60000, // Update every 60 seconds
  })

  // Fetch rebalance status for reserve-aware budget calculations
  const { data: rebalanceStatus } = useQuery({
    queryKey: ['rebalance-status', accountId],
    queryFn: () => rebalanceApi.getStatus(accountId!),
    enabled: accountId != null,
    refetchInterval: 60000,
  })

  // Fetch available templates
  const { data: templates = [] } = useQuery({
    queryKey: ['templates'],
    queryFn: templatesApi.getAll,
  })

  // Fetch available trading pairs for the selected account's exchange
  const { data: productsData } = useQuery({
    queryKey: ['available-products', accountId],
    queryFn: async () => {
      const params = accountId != null ? { account_id: accountId } : {}
      const response = await api.get('/products', { params })
      return response.data
    },
    enabled: accountId != null,
    staleTime: 3600000, // Cache for 1 hour (product list rarely changes)
  })

  // Generate trading pairs from all available products
  const TRADING_PAIRS = useMemo<TradingPair[]>(() => {
    if (!productsData?.products) {
      return DEFAULT_TRADING_PAIRS
    }
    return convertProductsToTradingPairs(productsData.products)
  }, [productsData])

  return {
    bots,
    botsLoading,
    botsFetching,
    strategies,
    portfolio,
    portfolioLoading,
    aggregateData,
    rebalanceStatus,
    templates,
    productsData,
    TRADING_PAIRS
  }
}
