/**
 * Tests for useBotForm hook.
 *
 * Verifies template loading, strategy change handling, parameter change
 * logic (including max_concurrent_deals / max_simultaneous_same_pair capping),
 * form submission (create + update), and coin category fetching.
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { useBotForm } from './useBotForm'
import type { BotFormData, ValidationError } from '../../../components/bots'
import type { Bot } from '../../../types'

// ---------- Mocks ----------

const mockAddToast = vi.fn()
vi.mock('../../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

vi.mock('../../../services/api', () => ({
  blacklistApi: {
    getAll: vi.fn(),
  },
  authFetch: vi.fn(),
}))

import { authFetch, blacklistApi } from '../../../services/api'

// ---------- Helpers ----------

function createFormData(overrides: Partial<BotFormData> = {}): BotFormData {
  return {
    name: '',
    description: '',
    market_type: 'spot',
    strategy_type: '',
    product_id: 'ETH-BTC',
    product_ids: [],
    split_budget_across_pairs: false,
    reserved_btc_balance: 0,
    reserved_usd_balance: 0,
    budget_percentage: 0,
    check_interval_seconds: 300,
    strategy_config: {},
    exchange_type: 'cex',
    ...overrides,
  }
}

function createDefaultProps(overrides: Record<string, unknown> = {}) {
  return {
    showModal: false,
    formData: createFormData(),
    setFormData: vi.fn(),
    editingBot: null as Bot | null,
    templates: [],
    strategies: [],
    TRADING_PAIRS: [],
    validationErrors: [] as ValidationError[],
    selectedAccount: { id: 1, name: 'Test Account' },
    createBot: { mutate: vi.fn() },
    updateBot: { mutate: vi.fn() },
    ...overrides,
  }
}

// ---------- Suite ----------

describe('useBotForm', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    mockAddToast.mockClear()
    vi.mocked(blacklistApi.getAll).mockReset()
    vi.mocked(blacklistApi.getAll).mockResolvedValue([])
    vi.mocked(authFetch).mockReset()
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        account_id: 1,
        enabled: false,
        n: 0,
        window_days: 30,
        pairs: [],
      }),
    } as Response)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  // ---- Coin category fetching ----

  test('fetches coin categories when modal is shown', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'DOGE', reason: '[MEME] Meme coin', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'ETH', reason: '[APPROVED] Top crypto', created_at: '2025-01-01', user_override_category: null },
    ])

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(blacklistApi.getAll).toHaveBeenCalledWith(1)
      expect(result.current.coinCategoryData.coinCategories).toEqual(
        expect.objectContaining({
          DOGE: 'MEME',
          ETH: 'APPROVED',
        }),
      )
    })
  })

  test('reloads categories for the selected shared account', async () => {
    const props = createDefaultProps({
      showModal: true,
      selectedAccount: { id: 77, name: 'Shared Account' },
    })
    const { rerender } = renderHook(
      ({ hookProps }) => useBotForm(hookProps),
      { initialProps: { hookProps: props } },
    )

    await waitFor(() => {
      expect(blacklistApi.getAll).toHaveBeenCalledWith(77)
    })

    rerender({
      hookProps: {
        ...props,
        selectedAccount: { id: 88, name: 'Other Shared Account' },
      },
    })

    await waitFor(() => {
      expect(blacklistApi.getAll).toHaveBeenCalledWith(88)
    })
  })

  test('does not fetch categories when modal is hidden', () => {
    const props = createDefaultProps({ showModal: false })
    renderHook(() => useBotForm(props))

    expect(blacklistApi.getAll).not.toHaveBeenCalled()
  })

  test('flags categories loaded only after the fetch lands', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'ETH', reason: '[APPROVED] Top crypto', created_at: '2025-01-01', user_override_category: null },
    ])

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    expect(result.current.coinCategoryData.categoriesLoaded).toBe(false)

    await waitFor(() => {
      expect(result.current.coinCategoryData.categoriesLoaded).toBe(true)
    })
  })

  test('counts eligible coins per category within the bot market', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'ETH', reason: '[APPROVED] Top crypto', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'DOGE', reason: '[MEME] Meme coin', created_at: '2025-01-01', user_override_category: null },
      { id: 3, symbol: 'LINK', reason: '[APPROVED] Oracle', created_at: '2025-01-01', user_override_category: null },
    ])

    const props = createDefaultProps({
      showModal: true,
      TRADING_PAIRS: [
        { value: 'ETH-BTC', label: 'ETH/BTC', group: 'BTC', base: 'ETH' },
        { value: 'LINK-BTC', label: 'LINK/BTC', group: 'BTC', base: 'LINK' },
        { value: 'ETH-USD', label: 'ETH/USD', group: 'USD', base: 'ETH' },
        { value: 'DOGE-USD', label: 'DOGE/USD', group: 'USD', base: 'DOGE' },
      ],
    })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      // Bot market is BTC (product_id ETH-BTC): only BTC pairs count,
      // USD-only DOGE must not leak in.
      expect(result.current.coinCategoryData.marketCategoryCounts).toEqual({
        APPROVED: 2,
      })
    })
  })

  test('counts checked pairs per category when pairs are selected', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'ETH', reason: '[APPROVED] Top crypto', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'DOGE', reason: '[MEME] Meme coin', created_at: '2025-01-01', user_override_category: null },
      { id: 3, symbol: 'LINK', reason: '[APPROVED] Oracle', created_at: '2025-01-01', user_override_category: null },
    ])

    // x-ALL bulk-fills product_ids — the checked list IS the bot's universe,
    // so the cards describe it (not the market group).
    const props = createDefaultProps({
      showModal: true,
      formData: createFormData({ product_ids: ['ETH-BTC', 'DOGE-USD', 'LINK-BTC'] }),
      TRADING_PAIRS: [
        { value: 'ETH-BTC', label: 'ETH/BTC', group: 'BTC', base: 'ETH' },
        { value: 'LINK-BTC', label: 'LINK/BTC', group: 'BTC', base: 'LINK' },
        { value: 'DOGE-BTC', label: 'DOGE/BTC', group: 'BTC', base: 'DOGE' },
      ],
    })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.marketCategoryCounts).toEqual({
        APPROVED: 2,
        MEME: 1,
      })
    })
  })

  test('market counts are null when the modal is hidden', () => {
    const props = createDefaultProps({ showModal: false })
    const { result } = renderHook(() => useBotForm(props))

    expect(result.current.coinCategoryData.marketCategoryCounts).toBeNull()
  })

  test('respects user_override_category over parsed category', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'DOGE', reason: '[MEME] Meme coin', created_at: '2025-01-01', user_override_category: 'APPROVED' },
    ])

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.DOGE).toBe('APPROVED')
      expect(result.current.coinCategoryData.overriddenCoins.has('DOGE')).toBe(true)
    })
  })

  test('categorizes entries without category prefix as BLACKLISTED', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'SCAM', reason: 'Scam token', created_at: '2025-01-01', user_override_category: null },
    ])

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.SCAM).toBe('BLACKLISTED')
    })
  })

  test('counts DELIST_RISK entries separately from BLACKLISTED', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      {
        id: 1,
        symbol: 'RISK',
        reason: '[DELIST_RISK] Thin liquidity (was APPROVED)',
        created_at: '2025-01-01',
        user_override_category: null,
      },
      {
        id: 2,
        symbol: 'SCAM',
        reason: 'Abandoned project',
        created_at: '2025-01-01',
        user_override_category: null,
      },
    ])

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.RISK).toBe('DELIST_RISK')
      expect(result.current.coinCategoryData.categoryCounts.DELIST_RISK).toBe(1)
      expect(result.current.coinCategoryData.categoryCounts.BLACKLISTED).toBe(1)
    })
  })

  // ---- loadTemplate ----

  test('loadTemplate populates form with template data', () => {
    const setFormData = vi.fn()
    const template = {
      id: 1,
      name: 'Aggressive DCA',
      description: 'High frequency DCA',
      market_type: 'spot',
      strategy_type: 'dca_bot_v2',
      product_ids: ['ETH-BTC', 'SOL-BTC'],
      split_budget_across_pairs: true,
      reserved_btc_balance: 0.1,
      reserved_usd_balance: 500,
      budget_percentage: 10,
      check_interval_seconds: 120,
      strategy_config: { base_order_percentage: 5 },
      exchange_type: 'cex',
    }

    const props = createDefaultProps({ templates: [template], setFormData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      result.current.loadTemplate(1)
    })

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Aggressive DCA (Copy)',
        strategy_type: 'dca_bot_v2',
        product_ids: ['ETH-BTC', 'SOL-BTC'],
        split_budget_across_pairs: true,
      }),
    )
  })

  test('loadTemplate does nothing for non-existent template', () => {
    const setFormData = vi.fn()
    const props = createDefaultProps({ templates: [], setFormData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      result.current.loadTemplate(999)
    })

    expect(setFormData).not.toHaveBeenCalled()
  })

  // ---- handleStrategyChange ----

  test('handleStrategyChange updates strategy_type and fills default config', () => {
    const setFormData = vi.fn()
    const strategies = [
      {
        id: 'dca_bot_v2',
        name: 'DCA Bot V2',
        description: 'Dollar cost averaging',
        parameters: [
          { name: 'base_order_percentage', default: 5 },
          { name: 'max_concurrent_deals', default: 3 },
        ],
      },
    ]

    const formData = createFormData()
    const props = createDefaultProps({ strategies, setFormData, formData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      result.current.handleStrategyChange('dca_bot_v2')
    })

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_type: 'dca_bot_v2',
        strategy_config: {
          base_order_percentage: 5,
          max_concurrent_deals: 3,
        },
      }),
    )
  })

  test('handleStrategyChange does nothing for unknown strategy', () => {
    const setFormData = vi.fn()
    const props = createDefaultProps({ strategies: [], setFormData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      result.current.handleStrategyChange('nonexistent')
    })

    expect(setFormData).not.toHaveBeenCalled()
  })

  // ---- handleParamChange ----

  test('handleParamChange updates a simple parameter', () => {
    const setFormData = vi.fn()
    const formData = createFormData({
      strategy_config: { base_order_percentage: 5, max_concurrent_deals: 3 },
    })
    const props = createDefaultProps({ setFormData, formData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      result.current.handleParamChange('base_order_percentage', 10)
    })

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_config: expect.objectContaining({
          base_order_percentage: 10,
          max_concurrent_deals: 3,
        }),
      }),
    )
  })

  test('handleParamChange caps max_simultaneous_same_pair when max_concurrent_deals decreases', () => {
    const setFormData = vi.fn()
    const formData = createFormData({
      strategy_config: {
        max_concurrent_deals: 5,
        max_simultaneous_same_pair: 4,
      },
    })
    const props = createDefaultProps({ setFormData, formData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      // Decrease max_concurrent_deals to 2, which is below max_simultaneous_same_pair (4)
      result.current.handleParamChange('max_concurrent_deals', 2)
    })

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_config: expect.objectContaining({
          max_concurrent_deals: 2,
          max_simultaneous_same_pair: 2,
        }),
      }),
    )
  })

  test('handleParamChange caps max_simultaneous_same_pair at max_concurrent_deals', () => {
    const setFormData = vi.fn()
    const formData = createFormData({
      strategy_config: {
        max_concurrent_deals: 3,
        max_simultaneous_same_pair: 1,
      },
    })
    const props = createDefaultProps({ setFormData, formData })
    const { result } = renderHook(() => useBotForm(props))

    act(() => {
      // Try to set max_simultaneous_same_pair to 5, should cap at max_concurrent_deals (3)
      result.current.handleParamChange('max_simultaneous_same_pair', 5)
    })

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_config: expect.objectContaining({
          max_concurrent_deals: 3,
          max_simultaneous_same_pair: 3,
        }),
      }),
    )
  })

  test.each([true, false, undefined])('persists streaming preference %s on create', (preference) => {
    const props = createDefaultProps({ formData: createFormData({
      product_ids: ['ETH-BTC'], strategy_config: preference === undefined
        ? {} : { streaming_enabled: preference },
    }) })
    const { result } = renderHook(() => useBotForm(props))
    act(() => result.current.handleSubmit({ preventDefault: vi.fn() } as unknown as React.FormEvent))
    expect(props.createBot.mutate).toHaveBeenCalledWith(expect.objectContaining({
      strategy_config: { streaming_enabled: preference ?? true },
    }))
  })

  test.each([true, false, undefined])('preserves streaming preference %s on edit', (preference) => {
    const config = preference === undefined ? {} : { streaming_enabled: preference }
    const props = createDefaultProps({
      editingBot: { id: 42, account_id: 1 } as Bot,
      formData: createFormData({ product_ids: ['ETH-BTC'], strategy_config: config }),
    })
    const { result } = renderHook(() => useBotForm(props))
    act(() => result.current.handleSubmit({ preventDefault: vi.fn() } as unknown as React.FormEvent))
    expect(props.updateBot.mutate).toHaveBeenCalledWith({ id: 42, data: expect.objectContaining({
      strategy_config: config,
    }) })
  })

  test('changing strategy preserves an explicit streaming opt-out', () => {
    const props = createDefaultProps({
      formData: createFormData({ strategy_config: { streaming_enabled: false } }),
      strategies: [{ id: 'indicator_based', parameters: [] }],
    })
    const { result } = renderHook(() => useBotForm(props))
    act(() => result.current.handleStrategyChange('indicator_based'))
    expect(props.setFormData).toHaveBeenCalledWith(expect.objectContaining({
      strategy_config: { streaming_enabled: false },
    }))
  })

  // ---- handleSubmit ----

  test('handleSubmit calls createBot.mutate for new bot', () => {
    const createBot = { mutate: vi.fn() }
    const formData = createFormData({
      name: 'My Bot',
      product_ids: ['ETH-BTC'],
      strategy_type: 'dca_bot_v2',
      strategy_config: { base_order_percentage: 5 },
    })
    const props = createDefaultProps({ createBot, formData })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(mockEvent.preventDefault).toHaveBeenCalled()
    expect(createBot.mutate).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'My Bot',
        product_ids: ['ETH-BTC'],
        strategy_type: 'dca_bot_v2',
        account_id: 1,
      }),
    )
  })

  test('handleSubmit calls updateBot.mutate when editing', () => {
    const updateBot = { mutate: vi.fn() }
    const editingBot = { id: 42, account_id: 1 } as Bot
    const formData = createFormData({
      name: 'Updated Bot',
      product_ids: ['SOL-BTC'],
      strategy_type: 'dca_bot_v2',
      strategy_config: { base_order_percentage: 3 },
    })
    const props = createDefaultProps({ updateBot, editingBot, formData })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(updateBot.mutate).toHaveBeenCalledWith({
      id: 42,
      data: expect.objectContaining({
        name: 'Updated Bot',
        product_ids: ['SOL-BTC'],
      }),
    })
  })

  test('handleSubmit strips BLACKLISTED from allowed_categories before save', () => {
    const createBot = { mutate: vi.fn() }
    const formData = createFormData({
      name: 'Legacy Bot',
      product_ids: ['ETH-BTC'],
      strategy_type: 'dca_bot_v2',
      strategy_config: {
        base_order_percentage: 5,
        allowed_categories: ['APPROVED', 'BLACKLISTED'],
      },
    })
    const props = createDefaultProps({ createBot, formData })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(createBot.mutate).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_config: expect.objectContaining({
          base_order_percentage: 5,
          allowed_categories: ['APPROVED'],
        }),
      }),
    )
  })

  test('handleSubmit shows toast and returns when validation errors exist', () => {
    const createBot = { mutate: vi.fn() }
    const validationErrors: ValidationError[] = [
      { field: 'base_order_value', message: 'Too low', calculated_value: 0.00001, minimum_required: 0.0001 },
    ]
    const formData = createFormData({ product_ids: ['ETH-BTC'] })
    const props = createDefaultProps({ createBot, formData, validationErrors })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(mockAddToast).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'error', title: 'Validation Error' }),
    )
    expect(createBot.mutate).not.toHaveBeenCalled()
  })

  test('handleSubmit shows toast when no account selected and not editing', () => {
    const createBot = { mutate: vi.fn() }
    const formData = createFormData({ product_ids: ['ETH-BTC'] })
    const props = createDefaultProps({ createBot, formData, selectedAccount: null })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(mockAddToast).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'error', title: 'No Account' }),
    )
    expect(createBot.mutate).not.toHaveBeenCalled()
  })

  test('handleSubmit shows toast when no trading pairs selected', () => {
    const createBot = { mutate: vi.fn() }
    const formData = createFormData({ product_ids: [] })
    const props = createDefaultProps({ createBot, formData })
    const { result } = renderHook(() => useBotForm(props))

    const mockEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent

    act(() => {
      result.current.handleSubmit(mockEvent)
    })

    expect(mockAddToast).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'error', title: 'No Pair Selected' }),
    )
    expect(createBot.mutate).not.toHaveBeenCalled()
  })

  // ---- effectiveMaxDeals & clamping ----

  test('calculates effectiveMaxDeals based on selected pairs and categories', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'ETH', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 3, symbol: 'DOGE', reason: '[MEME]', created_at: '2025-01-01', user_override_category: null },
    ])

    const formData = createFormData({
      product_ids: ['BTC-USD', 'ETH-USD', 'DOGE-USD'],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 2,
      }
    })

    const props = createDefaultProps({ showModal: true, formData })
    const { result } = renderHook(() => useBotForm(props))

    // Wait for categories to load
    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.BTC).toBe('APPROVED')
    })

    // Effective max is just the count of selected eligible coins.
    // max_simultaneous_same_pair does NOT multiply this number.
    expect(result.current.effectiveMaxDeals).toBe(2)
  })

  test('calculates effectiveMaxDeals based on market pairs when none selected', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'ETH', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 3, symbol: 'SOL', reason: '[MEME]', created_at: '2025-01-01', user_override_category: null },
    ])

    const tradingPairs = [
      { value: 'BTC-USD', label: 'BTC/USD', group: 'USD', base: 'BTC' },
      { value: 'ETH-USD', label: 'ETH/USD', group: 'USD', base: 'ETH' },
      { value: 'SOL-USD', label: 'SOL/USD', group: 'USD', base: 'SOL' },
      { value: 'ETH-BTC', label: 'ETH/BTC', group: 'BTC', base: 'ETH' },
    ]

    const formData = createFormData({
      product_id: 'BTC-USD', // Detect market USD from here
      product_ids: [],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 1,
      }
    })

    const props = createDefaultProps({ showModal: true, formData, TRADING_PAIRS: tradingPairs })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.BTC).toBe('APPROVED')
    })

    // USD market has BTC and ETH as approved. SOL is MEME.
    // 2 approved coins * 1 per pair = 2
    expect(result.current.effectiveMaxDeals).toBe(2)
  })

  test('does not auto-correct max_concurrent_deals when it exceeds effectiveMaxDeals', async () => {
    const setFormData = vi.fn()
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
    ])

    const formData = createFormData({
      product_ids: ['BTC-USD'],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 1,
        max_concurrent_deals: 10, // Higher than effective pair slots
      }
    })

    const props = createDefaultProps({ showModal: true, formData, setFormData })
    renderHook(() => useBotForm(props))

    // Wait a tick to confirm no auto-correct happens.
    await waitFor(() => {
      expect(setFormData).not.toHaveBeenCalled()
    })
  })

  test('does not cap max_simultaneous_same_pair when max_concurrent_deals exceeds effectiveMaxDeals', async () => {
    const setFormData = vi.fn()
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
    ])

    const formData = createFormData({
      product_ids: ['BTC-USD'],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 3,
        max_concurrent_deals: 10,
      }
    })

    const props = createDefaultProps({ showModal: true, formData, setFormData })
    renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(setFormData).not.toHaveBeenCalled()
    })
  })

  test('auto-correct does not fire when max_concurrent_deals is within limit', async () => {
    const setFormData = vi.fn()
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 2, symbol: 'ETH', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
      { id: 3, symbol: 'SOL', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
    ])

    const formData = createFormData({
      product_ids: ['BTC-USD', 'ETH-USD', 'SOL-USD'],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 1,
        max_concurrent_deals: 3, // Exactly at effectiveMaxDeals (3 coins * 1 = 3)
      }
    })

    const props = createDefaultProps({ showModal: true, formData, setFormData })
    renderHook(() => useBotForm(props))

    // Wait for categories to load (effect fires)
    await waitFor(() => {
      expect(blacklistApi.getAll).toHaveBeenCalled()
    })

    // setFormData should NOT have been called for auto-correction
    expect(setFormData).not.toHaveBeenCalled()
  })

  test('effectiveMaxDeals ignores max_simultaneous_same_pair', async () => {
    vi.mocked(blacklistApi.getAll).mockResolvedValue([
      { id: 1, symbol: 'BTC', reason: '[APPROVED]', created_at: '2025-01-01', user_override_category: null },
    ])

    const formData = createFormData({
      product_ids: ['BTC-USD'],
      strategy_config: {
        allowed_categories: ['APPROVED'],
        max_simultaneous_same_pair: 10,
      }
    })

    const props = createDefaultProps({ showModal: true, formData })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(result.current.coinCategoryData.coinCategories.BTC).toBe('APPROVED')
    })

    // Effective max is just the eligible coin count, not multiplied by mss.
    expect(result.current.effectiveMaxDeals).toBe(1)
  })

  // ---- Soft-block selector data ----

  test('loads soft-blocked pairs for the selected account', async () => {
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        account_id: 1,
        enabled: true,
        n: 1,
        window_days: 30,
        pairs: [
          { product_id: 'BAD-USD', pnl_usd: -42.5, rank: 1, blocked: true },
          { product_id: 'GOOD-USD', pnl_usd: 10, rank: 2, blocked: false },
        ],
      }),
    } as Response)

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      expect(authFetch).toHaveBeenCalledWith('/api/positions/realized-pnl?account_id=1&by_pair=1')
      expect(result.current.softBlockData.blockedByPair).toEqual({
        'BAD-USD': { rank: 1, pnlUsd: -42.5 },
      })
      expect(result.current.softBlockData.rankedCount).toBe(2)
    })
  })

  test('soft-block data is empty when modal is hidden', () => {
    const props = createDefaultProps({ showModal: false })
    const { result } = renderHook(() => useBotForm(props))

    expect(authFetch).not.toHaveBeenCalled()
    expect(result.current.softBlockData.blockedByPair).toEqual({})
  })

  test('selector follows backend blocked flags, not rank<=n', async () => {
    vi.mocked(authFetch).mockResolvedValue({
      ok: true,
      json: async () => ({
        account_id: 1,
        enabled: true,
        n: 1,
        window_days: 30,
        pairs: [
          { product_id: 'FLAG-OUT', pnl_usd: -1, rank: 5, blocked: true },
          { product_id: 'UNFLAG-IN', pnl_usd: -50, rank: 1, blocked: false },
        ],
      }),
    } as Response)

    const props = createDefaultProps({ showModal: true })
    const { result } = renderHook(() => useBotForm(props))

    await waitFor(() => {
      // Backend wins: the flagged rank-5 pair shades, the unflagged
      // rank-1 pair never does even though rank<=n.
      expect(result.current.softBlockData.blockedByPair).toEqual({
        'FLAG-OUT': { rank: 5, pnlUsd: -1 },
      })
    })
  })
})
