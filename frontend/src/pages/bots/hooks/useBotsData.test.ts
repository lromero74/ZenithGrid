/**
 * Tests for useBotsData hook.
 *
 * Verifies multi-query fetching (bots, strategies, portfolio, aggregate,
 * templates, products), server-side account filtering, and trading pairs
 * derivation from product data.
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { useBotsData } from './useBotsData'
import type { Bot } from '../../../types'

// ---------- Mocks ----------

vi.mock('../../../services/api', () => ({
  botsApi: {
    getAll: vi.fn(),
    getStrategies: vi.fn(),
  },
  templatesApi: {
    getAll: vi.fn(),
  },
  accountApi: {
    getAggregateValue: vi.fn(),
  },
  authFetch: vi.fn(),
  api: {
    get: vi.fn(),
  },
}))

vi.mock('../../../components/bots', () => ({
  convertProductsToTradingPairs: vi.fn(),
  DEFAULT_TRADING_PAIRS: [
    { value: 'BTC-USD', label: 'BTC/USD', group: 'USD', base: 'BTC' },
    { value: 'ETH-USD', label: 'ETH/USD', group: 'USD', base: 'ETH' },
    { value: 'ETH-BTC', label: 'ETH/BTC', group: 'BTC', base: 'ETH' },
  ],
}))

import { botsApi, templatesApi, accountApi, authFetch, api } from '../../../services/api'
import { convertProductsToTradingPairs, DEFAULT_TRADING_PAIRS } from '../../../components/bots'

// ---------- Helpers ----------

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: queryClient }, children)
  }
}

const mockBots: Bot[] = [
  { id: 1, name: 'Bot A', account_id: 1, is_active: true, strategy_type: 'dca_bot_v2', strategy_config: {}, product_id: 'ETH-BTC', reserved_btc_balance: 0, reserved_usd_balance: 0, budget_percentage: 5, created_at: '', updated_at: '', last_signal_check: null, description: null },
  { id: 2, name: 'Bot B', account_id: 2, is_active: false, strategy_type: 'dca_bot_v2', strategy_config: {}, product_id: 'SOL-BTC', reserved_btc_balance: 0, reserved_usd_balance: 0, budget_percentage: 10, created_at: '', updated_at: '', last_signal_check: null, description: null },
  { id: 3, name: 'Bot C', account_id: 1, is_active: true, strategy_type: 'grid_bot', strategy_config: {}, product_id: 'BTC-USD', reserved_btc_balance: 0, reserved_usd_balance: 0, budget_percentage: 15, created_at: '', updated_at: '', last_signal_check: null, description: null },
]

const mockStrategies = [
  { id: 'dca_bot_v2', name: 'DCA Bot', description: 'Dollar cost average', parameters: [] },
]

const mockPortfolio = { total_btc_value: 2.5, total_usd_value: 150000 }

const mockTemplates = [
  { id: 1, name: 'Aggressive', strategy_type: 'dca_bot_v2' },
]

// ---------- Suite ----------

describe('useBotsData', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.clearAllMocks()

    // Set up default mock implementations
    // botsApi.getAll now filters server-side by accountId
    vi.mocked(botsApi.getAll).mockImplementation(async (_projection?: string, accountId?: number) => {
      if (accountId === undefined) return mockBots
      return mockBots.filter(b => b.account_id === accountId)
    })
    vi.mocked(botsApi.getStrategies).mockResolvedValue(mockStrategies as unknown as Awaited<ReturnType<typeof botsApi.getStrategies>>)
    vi.mocked(templatesApi.getAll).mockResolvedValue(mockTemplates)
    vi.mocked(accountApi.getAggregateValue).mockResolvedValue({ total_btc: 2.5, total_usd: 150000 } as unknown as Awaited<ReturnType<typeof accountApi.getAggregateValue>>)
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(mockPortfolio),
    } as Response)
    vi.mocked(api.get).mockResolvedValue({ data: { products: [] } })
    vi.mocked(convertProductsToTradingPairs).mockReturnValue([])
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  test('fetches account-scoped bots and returns them', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    expect(result.current.bots).toHaveLength(2)
    expect(botsApi.getAll).toHaveBeenCalledWith('30d', 1)
  })

  test('does not issue account queries while account selection is loading', async () => {
    renderHook(
      () => useBotsData({ selectedAccount: null, selectedAccountId: null, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await Promise.resolve()
    expect(botsApi.getAll).not.toHaveBeenCalled()
    expect(accountApi.getAggregateValue).not.toHaveBeenCalled()
    expect(authFetch).not.toHaveBeenCalled()
    expect(api.get).not.toHaveBeenCalled()
  })

  test('filters bots by selected account', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    // Only bots with account_id === 1 should be returned
    expect(result.current.bots).toHaveLength(2)
    expect(result.current.bots.every((b: Bot) => b.account_id === 1)).toBe(true)
  })

  test('returns empty array when selected account has no bots', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 999 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    expect(result.current.bots).toHaveLength(0)
  })

  test('fetches strategies', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.strategies).toHaveLength(1)
    })

    expect(result.current.strategies[0].id).toBe('dca_bot_v2')
  })

  test('fetches account-specific portfolio when account is selected', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.portfolioLoading).toBe(false)
    })

    expect(authFetch).toHaveBeenCalledWith('/api/accounts/1/portfolio')
    expect(result.current.portfolio).toEqual(mockPortfolio)
  })

  test('does not fetch a default portfolio when no account is selected', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: null, selectedAccountId: null, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await Promise.resolve()
    expect(result.current.portfolio).toBeUndefined()
    expect(result.current.portfolioLoading).toBe(false)
  })

  test('fetches templates', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.templates).toHaveLength(1)
    })

    expect(result.current.templates[0].name).toBe('Aggressive')
  })

  test('returns DEFAULT_TRADING_PAIRS when no products data', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: {} })

    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    expect(result.current.TRADING_PAIRS).toEqual(DEFAULT_TRADING_PAIRS)
  })

  test('converts products to trading pairs when products data is available', async () => {
    const products = [
      { base_currency: 'ETH', quote_currency: 'BTC', product_id: 'ETH-BTC' },
      { base_currency: 'SOL', quote_currency: 'USD', product_id: 'SOL-USD' },
    ]
    const convertedPairs = [
      { value: 'ETH-BTC', label: 'ETH/BTC', group: 'BTC', base: 'ETH' },
      { value: 'SOL-USD', label: 'SOL/USD', group: 'USD', base: 'SOL' },
    ]
    vi.mocked(api.get).mockResolvedValue({ data: { products } })
    vi.mocked(convertProductsToTradingPairs).mockReturnValue(convertedPairs)

    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.TRADING_PAIRS).toHaveLength(2)
    })

    expect(convertProductsToTradingPairs).toHaveBeenCalledWith(products)
    expect(result.current.TRADING_PAIRS).toEqual(convertedPairs)
  })

  test('passes account_id to products endpoint when account is selected', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { products: [] } })

    renderHook(
      () => useBotsData({ selectedAccount: { id: 5 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/products', { params: { account_id: 5 } })
    })
  })

  test('does not fetch products when no account is selected', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { products: [] } })

    renderHook(
      () => useBotsData({ selectedAccount: null, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await Promise.resolve()
    expect(api.get).not.toHaveBeenCalled()
  })

  test('fetches aggregate data', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.aggregateData).toBeDefined()
    })

    expect(accountApi.getAggregateValue).toHaveBeenCalled()
  })

  test('defaults to empty arrays when queries fail', async () => {
    vi.mocked(botsApi.getAll).mockRejectedValue(new Error('Network error'))
    vi.mocked(botsApi.getStrategies).mockRejectedValue(new Error('Network error'))
    vi.mocked(templatesApi.getAll).mockRejectedValue(new Error('Network error'))

    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '30d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    // Defaults defined in useQuery: `data: bots = []`
    expect(result.current.bots).toEqual([])
    expect(result.current.strategies).toEqual([])
    expect(result.current.templates).toEqual([])
  })

  test('does not show the previous account bots after an account switch', async () => {
    let resolveB!: (value: Bot[]) => void
    const pendingB = new Promise<Bot[]>((res) => {
      resolveB = res
    })
    vi.mocked(botsApi.getAll).mockImplementation(async (_projection?: string, accountId?: number) => {
      if (accountId === 2) return pendingB
      if (accountId === undefined) return mockBots
      return mockBots.filter(b => b.account_id === accountId)
    })

    const { result, rerender } = renderHook(
      ({ accountId, timeframe }: { accountId: number; timeframe: string }) =>
        useBotsData({ selectedAccount: { id: accountId }, projectionTimeframe: timeframe as never }),
      { wrapper: createWrapper(), initialProps: { accountId: 1, timeframe: '30d' } },
    )
    await waitFor(() => {
      expect(result.current.bots).toHaveLength(2)
    })

    // While account 2's bots are in flight, account 1's bots must not render
    // as account 2's (cross-account contamination).
    rerender({ accountId: 2, timeframe: '30d' })
    expect(result.current.bots).toEqual([])

    resolveB(mockBots.filter(b => b.account_id === 2))
    await waitFor(() => {
      expect(result.current.bots).toHaveLength(1)
      expect(result.current.bots[0].account_id).toBe(2)
    })
  })

  test('keeps previous bots on a timeframe change within the same account', async () => {
    let resolve7d!: (value: Bot[]) => void
    const pending7d = new Promise<Bot[]>((res) => {
      resolve7d = res
    })
    vi.mocked(botsApi.getAll).mockImplementation(async (projection?: string, accountId?: number) => {
      if (projection === '7d') return pending7d
      if (accountId === undefined) return mockBots
      return mockBots.filter(b => b.account_id === accountId)
    })

    const { result, rerender } = renderHook(
      ({ timeframe }: { timeframe: string }) =>
        useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: timeframe as never }),
      { wrapper: createWrapper(), initialProps: { timeframe: '30d' } },
    )
    await waitFor(() => {
      expect(result.current.bots).toHaveLength(2)
    })

    // Same account, new timeframe: keepPreviousData still applies.
    rerender({ timeframe: '7d' })
    expect(result.current.bots).toHaveLength(2)

    resolve7d(mockBots.filter(b => b.account_id === 1))
    await waitFor(() => {
      expect(result.current.bots).toHaveLength(2)
    })
  })

  test('uses different projection timeframes', async () => {
    const { result } = renderHook(
      () => useBotsData({ selectedAccount: { id: 1 }, projectionTimeframe: '7d' }),
      { wrapper: createWrapper() },
    )

    await waitFor(() => {
      expect(result.current.botsLoading).toBe(false)
    })

    expect(botsApi.getAll).toHaveBeenCalledWith('7d', 1)
  })
})
