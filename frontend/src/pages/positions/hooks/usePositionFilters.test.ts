/**
 * Tests for usePositionFilters hook
 *
 * Verifies localStorage persistence, filter/sort logic across multiple dimensions,
 * default values, memoized filtering, and the clearFilters action.
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { usePositionFilters } from './usePositionFilters'
import type { Position } from '../../../types'

function makePosition(overrides: Partial<Position & { _cachedPnL?: unknown }> = {}): Position & { _cachedPnL?: unknown } {
  return {
    id: 1,
    status: 'open',
    bot_id: 1,
    product_id: 'ETH-USD',
    opened_at: '2025-01-01T00:00:00Z',
    closed_at: null,
    initial_quote_balance: 100,
    max_quote_allowed: 200,
    total_quote_spent: 50,
    total_base_acquired: 0.5,
    average_buy_price: 100,
    sell_price: null,
    total_quote_received: null,
    profit_quote: null,
    profit_percentage: null,
    trade_count: 1,
    ...overrides,
  }
}

beforeEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('usePositionFilters default values', () => {
  test('returns default filter values when localStorage is empty', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.filterBot).toBe('all')
    expect(result.current.filterMarket).toBe('all')
    expect(result.current.filterPair).toBe('all')
    expect(result.current.sortBy).toBe('created')
    expect(result.current.sortOrder).toBe('desc')
    expect(result.current.viewMode).toBe('table')
    expect(result.current.soDisplayLimit).toBe(1)
  })

  test('returns empty openPositions for empty input', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.openPositions).toEqual([])
    expect(result.current.uniquePairs).toEqual([])
  })
})

describe('usePositionFilters localStorage persistence', () => {
  test('restores filterBot from localStorage', () => {
    localStorage.setItem('zenith-positions-filter-bot', '5')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.filterBot).toBe(5)
  })

  test('restores filterMarket from localStorage', () => {
    localStorage.setItem('zenith-positions-filter-market', 'BTC')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.filterMarket).toBe('BTC')
  })

  test('restores filterPair from localStorage', () => {
    localStorage.setItem('zenith-positions-filter-pair', 'SOL-USD')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.filterPair).toBe('SOL-USD')
  })

  test('restores sortBy from localStorage', () => {
    localStorage.setItem('zenith-positions-sort-by', 'pnl')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.sortBy).toBe('pnl')
  })

  test('restores viewMode from localStorage', () => {
    localStorage.setItem('zenith-positions-view-mode', 'grid')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.viewMode).toBe('grid')
  })

  test('falls back to table for an invalid stored viewMode', () => {
    localStorage.setItem('zenith-positions-view-mode', 'bogus')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.viewMode).toBe('table')
  })

  test('persists viewMode to localStorage when changed', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => { result.current.setViewMode('list') })

    expect(localStorage.getItem('zenith-positions-view-mode')).toBe('list')
  })

  test('restores sortOrder from localStorage', () => {
    localStorage.setItem('zenith-positions-sort-order', 'asc')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.sortOrder).toBe('asc')
  })

  test('persists filterBot to localStorage when changed', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => { result.current.setFilterBot(3) })

    expect(localStorage.getItem('zenith-positions-filter-bot')).toBe('3')
  })

  test('persists sortBy to localStorage when changed', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => { result.current.setSortBy('invested') })

    expect(localStorage.getItem('zenith-positions-sort-by')).toBe('invested')
  })

  test('returns default for "all" string in filterBot localStorage', () => {
    localStorage.setItem('zenith-positions-filter-bot', 'all')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.filterBot).toBe('all')
  })

  test('restores soDisplayLimit from localStorage', () => {
    localStorage.setItem('zenith-positions-so-limit', '2')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.soDisplayLimit).toBe(2)
  })

  test('falls back to the default (1) for an invalid stored soDisplayLimit', () => {
    localStorage.setItem('zenith-positions-so-limit', 'bogus')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.soDisplayLimit).toBe(1)
  })

  test('restores an explicit "all" choice from localStorage', () => {
    localStorage.setItem('zenith-positions-so-limit', 'all')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    expect(result.current.soDisplayLimit).toBe('all')
  })

  test('persists soDisplayLimit to localStorage when changed', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => { result.current.setSoDisplayLimit(3) })

    expect(localStorage.getItem('zenith-positions-so-limit')).toBe('3')
  })
})

describe('usePositionFilters filtering logic', () => {
  const positions = [
    makePosition({ id: 1, status: 'open', bot_id: 1, product_id: 'ETH-USD' }),
    makePosition({ id: 2, status: 'open', bot_id: 2, product_id: 'SOL-USD' }),
    makePosition({ id: 3, status: 'open', bot_id: 1, product_id: 'ETH-BTC' }),
    makePosition({ id: 4, status: 'closed', bot_id: 1, product_id: 'ETH-USD', closed_at: '2025-02-01T00:00:00Z' }),
  ]

  test('filters to only open positions', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).not.toContain(4)
    expect(ids).toHaveLength(3)
  })

  test('filters by bot_id', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setFilterBot(2) })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([2])
  })

  test('filters by USD market', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setFilterMarket('USD') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toContain(1)
    expect(ids).toContain(2)
    expect(ids).not.toContain(3) // ETH-BTC should be excluded
  })

  test('filters by BTC market', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setFilterMarket('BTC') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([3])
  })

  test('filters by specific pair', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setFilterPair('SOL-USD') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([2])
  })

  test('combines bot filter and market filter', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => {
      result.current.setFilterBot(1)
      result.current.setFilterMarket('USD')
    })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([1])
  })
})

describe('usePositionFilters sorting logic', () => {
  const positions = [
    makePosition({
      id: 1, status: 'open', opened_at: '2025-01-01T00:00:00Z',
      total_quote_spent: 100, product_id: 'BTC-USD', bot_id: 2,
      _cachedPnL: { percent: 5 },
    }),
    makePosition({
      id: 2, status: 'open', opened_at: '2025-03-01T00:00:00Z',
      total_quote_spent: 50, product_id: 'ETH-USD', bot_id: 1,
      _cachedPnL: { percent: -2 },
    }),
    makePosition({
      id: 3, status: 'open', opened_at: '2025-02-01T00:00:00Z',
      total_quote_spent: 200, product_id: 'SOL-USD', bot_id: 3,
      _cachedPnL: { percent: 10 },
    }),
  ]

  test('sorts by created date descending by default', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([2, 3, 1]) // newest first
  })

  test('sorts by created date ascending', () => {
    localStorage.setItem('zenith-positions-sort-order', 'asc')

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([1, 3, 2]) // oldest first
  })

  test('sorts by pnl descending', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setSortBy('pnl') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([3, 1, 2]) // highest pnl first
  })

  test('sorts by invested descending', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setSortBy('invested') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([3, 1, 2]) // highest invested first
  })

  test('sorts by pair alphabetically descending', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setSortBy('pair') })

    // desc: SOL > ETH > BTC
    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([3, 2, 1])
  })

  test('sorts by bot_id ascending', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => {
      result.current.setSortBy('bot')
      result.current.setSortOrder('asc')
    })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toEqual([2, 1, 3]) // bot 1, 2, 3
  })
})

describe('usePositionFilters uniquePairs', () => {
  test('returns unique pairs from open positions only', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USD' }),
      makePosition({ id: 2, status: 'open', product_id: 'ETH-USD' }),
      makePosition({ id: 3, status: 'open', product_id: 'SOL-USD' }),
      makePosition({ id: 4, status: 'closed', product_id: 'BTC-USD', closed_at: '2025-01-01' }),
    ]

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    expect(result.current.uniquePairs).toHaveLength(2)
    expect(result.current.uniquePairs).toContainEqual({ value: 'ETH-USD', count: 2 })
    expect(result.current.uniquePairs).toContainEqual({ value: 'SOL-USD', count: 1 })
    expect(result.current.uniquePairs.map(p => p.value)).not.toContain('BTC-USD')
  })

  test('defaults product_id to ETH-BTC when missing', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: undefined }),
    ]

    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    expect(result.current.uniquePairs).toContainEqual({ value: 'ETH-BTC', count: 1 })
  })
})

describe('usePositionFilters uniqueMarkets — dynamic from positions', () => {
  test('includes only markets that have actual open positions', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USDC' }),
      makePosition({ id: 2, status: 'open', product_id: 'SOL-USDC' }),
    ]
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const markets = result.current.uniqueMarkets.map(m => m.value)
    expect(markets).toContain('USDC')
    expect(markets).not.toContain('USD')
    expect(markets).not.toContain('BTC')
  })

  test('includes USDC and BTC markets with correct counts', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USDC' }),
      makePosition({ id: 2, status: 'open', product_id: 'SOL-USDC' }),
      makePosition({ id: 3, status: 'open', product_id: 'ETH-BTC' }),
    ]
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const usdcMarket = result.current.uniqueMarkets.find(m => m.value === 'USDC')
    expect(usdcMarket).toBeDefined()
    expect(usdcMarket?.count).toBe(2)

    const btcMarket = result.current.uniqueMarkets.find(m => m.value === 'BTC')
    expect(btcMarket).toBeDefined()
    expect(btcMarket?.count).toBe(1)
  })

  test('does not include markets with no open positions', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USDC' }),
      makePosition({ id: 2, status: 'closed', product_id: 'ETH-BTC', closed_at: '2025-01-01' }),
    ]
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    const markets = result.current.uniqueMarkets.map(m => m.value)
    expect(markets).toContain('USDC')
    expect(markets).not.toContain('BTC') // closed position — not in uniqueMarkets
  })

  test('filtering by USDC shows only USDC positions', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USDC' }),
      makePosition({ id: 2, status: 'open', product_id: 'SOL-USDC' }),
      makePosition({ id: 3, status: 'open', product_id: 'ETH-BTC' }),
      makePosition({ id: 4, status: 'open', product_id: 'BTC-USD' }),
    ]
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    act(() => { result.current.setFilterMarket('USDC') })

    const ids = result.current.openPositions.map(p => p.id)
    expect(ids).toContain(1)
    expect(ids).toContain(2)
    expect(ids).not.toContain(3)
    expect(ids).not.toContain(4)
  })

  test('uniqueMarkets shows correct counts across all markets with bot filter active', () => {
    const positions = [
      makePosition({ id: 1, status: 'open', product_id: 'ETH-USDC', bot_id: 1 }),
      makePosition({ id: 2, status: 'open', product_id: 'ETH-BTC', bot_id: 1 }),
      makePosition({ id: 3, status: 'open', product_id: 'SOL-BTC', bot_id: 2 }),
    ]
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: positions })
    )

    // Filter by bot 1 — counts should reflect bot 1's positions only
    act(() => { result.current.setFilterBot(1) })

    const btcCount = result.current.uniqueMarkets.find(m => m.value === 'BTC')?.count
    expect(btcCount).toBe(1) // Only bot 1's BTC position
    const usdcCount = result.current.uniqueMarkets.find(m => m.value === 'USDC')?.count
    expect(usdcCount).toBe(1) // Only bot 1's USDC position
  })
})

describe('usePositionFilters clearFilters', () => {
  test('resets bot, market, and pair filters to all', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => {
      result.current.setFilterBot(5)
      result.current.setFilterMarket('USD')
      result.current.setFilterPair('ETH-USD')
    })

    expect(result.current.filterBot).toBe(5)
    expect(result.current.filterMarket).toBe('USD')
    expect(result.current.filterPair).toBe('ETH-USD')

    act(() => { result.current.clearFilters() })

    expect(result.current.filterBot).toBe('all')
    expect(result.current.filterMarket).toBe('all')
    expect(result.current.filterPair).toBe('all')
  })

  test('clearFilters does not reset sort settings', () => {
    const { result } = renderHook(() =>
      usePositionFilters({ positionsWithPnL: [] })
    )

    act(() => {
      result.current.setSortBy('pnl')
      result.current.setSortOrder('asc')
    })

    act(() => { result.current.clearFilters() })

    expect(result.current.sortBy).toBe('pnl')
    expect(result.current.sortOrder).toBe('asc')
  })
})
