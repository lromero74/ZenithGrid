/**
 * Tests for useNewsFilterState hook
 *
 * Verifies selection-state management, localStorage persistence, and
 * category/source toggling. This hook owns state ONLY — it does not depend
 * on fetched news/video data (that's useNewsFilters, which runs after the
 * data fetch and only needs the data for "toggle one source out of select-all").
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useNewsFilterState } from './useNewsFilterState'
import { NEWS_CATEGORIES } from '../../../types/newsTypes'

beforeEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useNewsFilterState initial state', () => {
  test('starts with all categories selected', () => {
    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.allCategoriesSelected).toBe(true)
    expect(result.current.selectedCategories.size).toBe(NEWS_CATEGORIES.length)
  })

  test('starts with all sources selected (selectAll mode)', () => {
    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.allSourcesSelected).toBe(true)
  })

  test('starts on page 1 with seenFilter "all"', () => {
    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.currentPage).toBe(1)
    expect(result.current.seenFilter).toBe('all')
    expect(result.current.fullArticlesOnly).toBe(false)
  })
})

describe('useNewsFilterState category toggling', () => {
  test('toggleCategory removes a category from selection', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleCategory('CryptoCurrency') })

    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(false)
    expect(result.current.allCategoriesSelected).toBe(false)
  })

  test('toggleCategory adds a previously removed category', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleCategory('CryptoCurrency') })
    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(false)

    act(() => { result.current.toggleCategory('CryptoCurrency') })
    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(true)
  })

  test('toggleAllCategories deselects all when all are selected', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllCategories() })

    expect(result.current.selectedCategories.size).toBe(0)
    expect(result.current.allCategoriesSelected).toBe(false)
  })

  test('toggleAllCategories selects all when none are selected', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllCategories() })
    expect(result.current.selectedCategories.size).toBe(0)

    act(() => { result.current.toggleAllCategories() })
    expect(result.current.selectedCategories.size).toBe(NEWS_CATEGORIES.length)
    expect(result.current.allCategoriesSelected).toBe(true)
  })

  test('toggleCategory resets current page to 1', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.setCurrentPage(3) })
    act(() => { result.current.toggleCategory('Finance') })

    expect(result.current.currentPage).toBe(1)
  })
})

describe('useNewsFilterState category deselect cascades to sources', () => {
  const sources = [
    {
      id: 'bitcoin-magazine',
      name: 'Bitcoin Magazine',
      website: 'https://bitcoinmagazine.com',
      category: 'CryptoCurrency',
    },
    {
      id: 'coindesk',
      name: 'CoinDesk',
      website: 'https://coindesk.com',
      category: 'CryptoCurrency',
    },
    { id: 'ft', name: 'FT', website: 'https://ft.com', category: 'Finance' },
  ]

  const selectSources = (result: { current: {
    setSourceSelectAll: (v: boolean) => void
    setSelectedSources: (s: Set<string>) => void
  } }, ids: string[]) => {
    act(() => {
      result.current.setSourceSelectAll(false)
      result.current.setSelectedSources(new Set(ids))
    })
  }

  test('deselecting a category drops its sources and keeps the rest', () => {
    const { result } = renderHook(() => useNewsFilterState())
    selectSources(result, ['bitcoin-magazine', 'ft'])

    act(() => { result.current.toggleCategory('CryptoCurrency', sources) })

    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(false)
    expect(result.current.selectedSources.has('bitcoin-magazine')).toBe(false)
    expect(result.current.selectedSources.has('ft')).toBe(true)
  })

  test('selecting a category does not auto-select sources', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleCategory('CryptoCurrency') })
    selectSources(result, ['ft'])

    act(() => { result.current.toggleCategory('CryptoCurrency', sources) })

    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(true)
    expect(result.current.selectedSources).toEqual(new Set(['ft']))
  })

  test('deselecting without a source list leaves sources untouched', () => {
    const { result } = renderHook(() => useNewsFilterState())
    selectSources(result, ['bitcoin-magazine'])

    act(() => { result.current.toggleCategory('CryptoCurrency') })

    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(false)
    expect(result.current.selectedSources.has('bitcoin-magazine')).toBe(true)
  })

  test('deselecting the last category keeps sources (empty = all)', () => {
    const { result } = renderHook(() => useNewsFilterState())

    for (const c of NEWS_CATEGORIES.filter((c) => c !== 'CryptoCurrency')) {
      act(() => { result.current.toggleCategory(c) })
    }
    expect(result.current.selectedCategories).toEqual(new Set(['CryptoCurrency']))
    selectSources(result, ['bitcoin-magazine'])

    act(() => { result.current.toggleCategory('CryptoCurrency', sources) })

    expect(result.current.selectedCategories.size).toBe(0)
    expect(result.current.selectedSources.has('bitcoin-magazine')).toBe(true)
  })

  test('toggleAllCategories to all and to empty never drops sources', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleCategory('CryptoCurrency') })
    selectSources(result, ['bitcoin-magazine'])

    act(() => { result.current.toggleAllCategories() })
    expect(result.current.allCategoriesSelected).toBe(true)
    expect(result.current.selectedSources.has('bitcoin-magazine')).toBe(true)

    act(() => { result.current.toggleAllCategories() })
    expect(result.current.selectedCategories.size).toBe(0)
    expect(result.current.selectedSources.has('bitcoin-magazine')).toBe(true)
  })
})

describe('useNewsFilterState video category deselect cascades to channels', () => {
  const channels = [
    {
      id: 'coin-bureau',
      name: 'Coin Bureau',
      website: 'https://youtube.com',
      description: 'Crypto channel',
      category: 'CryptoCurrency',
    },
    {
      id: 'linus',
      name: 'Linus',
      website: 'https://youtube.com',
      description: 'Tech channel',
      category: 'Technology',
    },
  ]

  test('deselecting a video category drops its channels and keeps the rest', () => {
    const { result } = renderHook(() => useNewsFilterState())
    act(() => {
      result.current.setVideoSourceSelectAll(false)
      result.current.setSelectedVideoSources(new Set(['coin-bureau', 'linus']))
    })

    act(() => { result.current.toggleVideoCategory('CryptoCurrency', channels) })

    expect(result.current.selectedVideoCategories.has('CryptoCurrency')).toBe(false)
    expect(result.current.selectedVideoSources.has('coin-bureau')).toBe(false)
    expect(result.current.selectedVideoSources.has('linus')).toBe(true)
  })

  test('deselecting the last video category keeps channels (empty = all)', () => {
    const { result } = renderHook(() => useNewsFilterState())

    for (const c of NEWS_CATEGORIES.filter((c) => c !== 'CryptoCurrency')) {
      act(() => { result.current.toggleVideoCategory(c) })
    }
    act(() => {
      result.current.setVideoSourceSelectAll(false)
      result.current.setSelectedVideoSources(new Set(['coin-bureau']))
    })

    act(() => { result.current.toggleVideoCategory('CryptoCurrency', channels) })

    expect(result.current.selectedVideoCategories.size).toBe(0)
    expect(result.current.selectedVideoSources.has('coin-bureau')).toBe(true)
  })
})

describe('useNewsFilterState source toggling', () => {
  test('toggleAllSources switches from all to none', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllSources() })

    expect(result.current.allSourcesSelected).toBe(false)
    expect(result.current.selectedSources.size).toBe(0)
  })

  test('toggleAllSources switches from none to all', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllSources() })
    expect(result.current.allSourcesSelected).toBe(false)

    act(() => { result.current.toggleAllSources() })
    expect(result.current.allSourcesSelected).toBe(true)
  })
})

describe('useNewsFilterState video toggles', () => {
  test('toggleVideoCategory removes a video category', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleVideoCategory('Technology') })

    expect(result.current.selectedVideoCategories.has('Technology')).toBe(false)
  })

  test('toggleAllVideoCategories toggles all video categories', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllVideoCategories() })
    expect(result.current.allVideoCategoriesSelected).toBe(false)
    expect(result.current.selectedVideoCategories.size).toBe(0)

    act(() => { result.current.toggleAllVideoCategories() })
    expect(result.current.allVideoCategoriesSelected).toBe(true)
  })

  test('toggleAllVideoSources toggles between all and none', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.toggleAllVideoSources() })
    expect(result.current.allVideoSourcesSelected).toBe(false)

    act(() => { result.current.toggleAllVideoSources() })
    expect(result.current.allVideoSourcesSelected).toBe(true)
  })
})

describe('useNewsFilterState seen filter', () => {
  test('setSeenFilter changes filter value', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.setSeenFilter('unseen') })
    expect(result.current.seenFilter).toBe('unseen')

    act(() => { result.current.setSeenFilter('seen') })
    expect(result.current.seenFilter).toBe('seen')
  })

  test('setSeenVideoFilter changes video filter value', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.setSeenVideoFilter('unseen') })
    expect(result.current.seenVideoFilter).toBe('unseen')
  })
})

describe('useNewsFilterState localStorage persistence', () => {
  test('saves filter state to localStorage', () => {
    const { result } = renderHook(() => useNewsFilterState())

    act(() => { result.current.setSeenFilter('unseen') })

    const saved = JSON.parse(localStorage.getItem('zenith-news-filters') || '{}')
    expect(saved.seenFilter).toBe('unseen')
  })

  test('restores filter state from localStorage', () => {
    localStorage.setItem('zenith-news-filters', JSON.stringify({
      selectedCategories: ['CryptoCurrency', 'Finance'],
      seenFilter: 'seen',
      currentPage: 2,
      fullArticlesOnly: true,
      sourceSelectAll: true,
      selectedSources: [],
      selectedVideoSources: [],
      videoSourceSelectAll: true,
      selectedVideoCategories: NEWS_CATEGORIES,
      videoPage: 1,
      seenVideoFilter: 'all',
    }))

    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.seenFilter).toBe('seen')
    expect(result.current.selectedCategories.size).toBe(2)
    expect(result.current.selectedCategories.has('CryptoCurrency')).toBe(true)
    expect(result.current.fullArticlesOnly).toBe(true)
  })

  test('handles corrupted localStorage gracefully', () => {
    localStorage.setItem('zenith-news-filters', '{invalid json')

    const { result } = renderHook(() => useNewsFilterState())

    // Should fall back to defaults without throwing
    expect(result.current.allCategoriesSelected).toBe(true)
    expect(result.current.seenFilter).toBe('all')
  })
})

describe('useNewsFilterState stale saved category self-heal', () => {
  test('loader drops a ghost category while keeping valid ones', () => {
    localStorage.setItem('zenith-news-filters', JSON.stringify({
      selectedCategories: ['CryptoCurrency', 'GhostCategory'],
      selectedVideoCategories: ['Finance', 'RenamedCategory'],
    }))

    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.selectedCategories).toEqual(new Set(['CryptoCurrency']))
    expect(result.current.selectedVideoCategories).toEqual(new Set(['Finance']))
  })

  test('ghost-only saved categories fall back to all-selected', () => {
    localStorage.setItem('zenith-news-filters', JSON.stringify({
      selectedCategories: ['GhostCategory'],
      selectedVideoCategories: ['AnotherGhost'],
    }))

    const { result } = renderHook(() => useNewsFilterState())

    expect(result.current.selectedCategories).toEqual(new Set(NEWS_CATEGORIES))
    expect(result.current.selectedVideoCategories).toEqual(new Set(NEWS_CATEGORIES))
    expect(result.current.allCategoriesSelected).toBe(true)
    expect(result.current.allVideoCategoriesSelected).toBe(true)
  })
})

describe('useNewsFilterState resetFilters', () => {
  test('reset from a dirty state restores every default', () => {
    localStorage.setItem('zenith-news-filters', JSON.stringify({
      selectedSources: ['coindesk'],
      sourceSelectAll: false,
      selectedCategories: ['CryptoCurrency'],
      selectedVideoSources: ['coin-bureau'],
      videoSourceSelectAll: false,
      selectedVideoCategories: ['Finance'],
      currentPage: 5,
      videoPage: 4,
      seenFilter: 'unseen',
      seenVideoFilter: 'seen',
      fullArticlesOnly: true,
    }))
    const { result } = renderHook(() => useNewsFilterState())
    expect(result.current.selectedCategories.has('Finance')).toBe(false)

    act(() => { result.current.resetFilters() })

    expect(result.current.selectedCategories).toEqual(new Set(NEWS_CATEGORIES))
    expect(result.current.allCategoriesSelected).toBe(true)
    expect(result.current.selectedVideoCategories).toEqual(new Set(NEWS_CATEGORIES))
    expect(result.current.allVideoCategoriesSelected).toBe(true)
    expect(result.current.allSourcesSelected).toBe(true)
    expect(result.current.selectedSources.size).toBe(0)
    expect(result.current.allVideoSourcesSelected).toBe(true)
    expect(result.current.selectedVideoSources.size).toBe(0)
    expect(result.current.currentPage).toBe(1)
    expect(result.current.videoPage).toBe(1)
    expect(result.current.seenFilter).toBe('all')
    expect(result.current.seenVideoFilter).toBe('all')
    expect(result.current.fullArticlesOnly).toBe(false)
  })

  test('reset removes the saved blob so defaults stick on reload', () => {
    localStorage.setItem('zenith-news-filters', JSON.stringify({
      selectedCategories: ['CryptoCurrency'],
      seenFilter: 'unseen',
    }))
    const removeSpy = vi.spyOn(Storage.prototype, 'removeItem')
    const { result, unmount } = renderHook(() => useNewsFilterState())

    act(() => { result.current.resetFilters() })

    expect(removeSpy).toHaveBeenCalledWith('zenith-news-filters')
    unmount()

    const { result: fresh } = renderHook(() => useNewsFilterState())
    expect(fresh.current.allCategoriesSelected).toBe(true)
    expect(fresh.current.seenFilter).toBe('all')
  })
})
