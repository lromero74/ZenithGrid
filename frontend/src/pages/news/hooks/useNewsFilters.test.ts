/**
 * Tests for useNewsFilters hook
 *
 * This hook runs AFTER articles/videos are fetched. It covers:
 * - toggleSource/toggleVideoSource (need the fetched source list to
 *   implement "deselect one, keep the rest" from select-all)
 * - video-side client-side filtering + pagination (articles are now
 *   server-paginated, so there's no equivalent article-filtering logic here)
 * - resetting to page 1 if the server reports fewer pages than expected
 */

import { describe, test, expect, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useNewsFilters } from './useNewsFilters'
import { NEWS_CATEGORIES } from '../../../types/newsTypes'
import type { NewsResponse, VideoResponse } from '../../../types/newsTypes'

const makeNewsData = (count: number): NewsResponse => ({
  news: Array.from({ length: count }, (_, i) => ({
    id: i + 1,
    title: `Article ${i + 1}`,
    url: `https://example.com/${i + 1}`,
    source: i % 2 === 0 ? 'src-a' : 'src-b',
    source_name: i % 2 === 0 ? 'Source A' : 'Source B',
    published: '2026-01-01',
    summary: `Summary ${i + 1}`,
    thumbnail: null,
    category: NEWS_CATEGORIES[i % NEWS_CATEGORIES.length],
  })),
  sources: [
    { id: 'src-a', name: 'Source A', website: 'https://a.com' },
    { id: 'src-b', name: 'Source B', website: 'https://b.com' },
  ],
  cached_at: '2026-01-01T00:00:00Z',
  cache_expires_at: '2026-01-01T01:00:00Z',
  total_items: count,
  page: 1,
  page_size: 50,
  total_pages: 1,
})

const makeVideoData = (count: number): VideoResponse => ({
  videos: Array.from({ length: count }, (_, i) => ({
    id: i + 100,
    title: `Video ${i + 1}`,
    url: `https://youtube.com/${i + 1}`,
    video_id: `vid-${i}`,
    source: i % 2 === 0 ? 'yt-a' : 'yt-b',
    source_name: i % 2 === 0 ? 'Channel A' : 'Channel B',
    channel_name: i % 2 === 0 ? 'Channel A' : 'Channel B',
    published: '2026-01-01',
    thumbnail: null,
    description: `Desc ${i + 1}`,
    category: NEWS_CATEGORIES[i % NEWS_CATEGORIES.length],
    is_seen: i % 2 === 0,
  })),
  sources: [
    { id: 'yt-a', name: 'Channel A', website: 'https://youtube.com/a', description: 'A' },
    { id: 'yt-b', name: 'Channel B', website: 'https://youtube.com/b', description: 'B' },
  ],
  cached_at: '2026-01-01T00:00:00Z',
  cache_expires_at: '2026-01-01T01:00:00Z',
  total_items: count,
})

function makeProps(overrides: Partial<Parameters<typeof useNewsFilters>[0]> = {}) {
  return {
    newsData: makeNewsData(24),
    videoData: makeVideoData(10),
    pageSize: 10,
    currentPage: 1,
    setCurrentPage: vi.fn(),
    videoPage: 1,
    setVideoPage: vi.fn(),
    selectedSources: new Set<string>(),
    sourceSelectAll: true,
    setSourceSelectAll: vi.fn(),
    setSelectedSources: vi.fn(),
    videoSourceSelectAll: true,
    setVideoSourceSelectAll: vi.fn(),
    selectedVideoSources: new Set<string>(),
    setSelectedVideoSources: vi.fn(),
    selectedCategories: new Set(NEWS_CATEGORIES),
    selectedVideoCategories: new Set(NEWS_CATEGORIES),
    seenVideoFilter: 'all' as const,
    ...overrides,
  }
}

describe('useNewsFilters toggleSource', () => {
  test('in selectAll mode, selects all sources except the toggled one', () => {
    const setSourceSelectAll = vi.fn()
    const setSelectedSources = vi.fn()
    const { result } = renderHook(() => useNewsFilters(makeProps({ setSourceSelectAll, setSelectedSources })))

    act(() => { result.current.toggleSource('src-a') })

    expect(setSourceSelectAll).toHaveBeenCalledWith(false)
    expect(setSelectedSources).toHaveBeenCalledWith(new Set(['src-b']))
  })

  test('outside selectAll mode, toggles a single source in the existing set', () => {
    const setSelectedSources = vi.fn()
    const { result } = renderHook(() => useNewsFilters(makeProps({
      sourceSelectAll: false,
      selectedSources: new Set(['src-a']),
      setSelectedSources,
    })))

    act(() => { result.current.toggleSource('src-b') })

    expect(setSelectedSources).toHaveBeenCalledWith(new Set(['src-a', 'src-b']))
  })
})

describe('useNewsFilters toggleVideoSource', () => {
  test('in selectAll mode, selects all video sources except the toggled one', () => {
    const setVideoSourceSelectAll = vi.fn()
    const setSelectedVideoSources = vi.fn()
    const { result } = renderHook(() => useNewsFilters(makeProps({ setVideoSourceSelectAll, setSelectedVideoSources })))

    act(() => { result.current.toggleVideoSource('yt-a') })

    expect(setVideoSourceSelectAll).toHaveBeenCalledWith(false)
    expect(setSelectedVideoSources).toHaveBeenCalledWith(new Set(['yt-b']))
  })
})

describe('useNewsFilters video filtering', () => {
  test('filters videos by category', () => {
    const { result } = renderHook(() => useNewsFilters(makeProps({
      selectedVideoCategories: new Set(['CryptoCurrency']),
    })))

    expect(result.current.filteredVideos.length).toBeGreaterThan(0)
    result.current.filteredVideos.forEach(v => expect(v.category).toBe('CryptoCurrency'))
  })

  test('empty video source selection with selectAll off returns empty', () => {
    const { result } = renderHook(() => useNewsFilters(makeProps({
      videoSourceSelectAll: false,
      selectedVideoSources: new Set(),
    })))

    expect(result.current.filteredVideos.length).toBe(0)
  })

  test('returns empty filteredVideos when videoData is undefined', () => {
    const { result } = renderHook(() => useNewsFilters(makeProps({ videoData: undefined })))

    expect(result.current.filteredVideos).toEqual([])
  })
})

describe('useNewsFilters video pagination', () => {
  test('paginatedVideos returns correct page size', () => {
    const { result } = renderHook(() => useNewsFilters(makeProps({
      videoData: makeVideoData(25),
      pageSize: 10,
    })))

    expect(result.current.paginatedVideos.length).toBe(10)
    expect(result.current.videoTotalPages).toBe(3)
  })
})

describe('useNewsFilters stale saved selection self-heal', () => {
  const staleNewsData: NewsResponse = {
    ...makeNewsData(4),
    sources: [
      { id: 'crypto-src', name: 'Crypto Src', website: 'https://c.com', category: 'CryptoCurrency' },
      { id: 'finance-src', name: 'Finance Src', website: 'https://f.com', category: 'Finance' },
    ],
  }
  const staleVideoData: VideoResponse = {
    ...makeVideoData(4),
    sources: [
      {
        id: 'crypto-chan',
        name: 'Crypto Chan',
        website: 'https://youtube.com/c',
        description: 'C',
        category: 'CryptoCurrency',
      },
      {
        id: 'tech-chan',
        name: 'Tech Chan',
        website: 'https://youtube.com/t',
        description: 'T',
        category: 'Technology',
      },
    ],
  }

  test('drops article sources whose category is not selected', () => {
    const setSelectedSources = vi.fn()
    renderHook(() => useNewsFilters(makeProps({
      newsData: staleNewsData,
      sourceSelectAll: false,
      selectedSources: new Set(['crypto-src', 'finance-src']),
      selectedCategories: new Set(['Finance']),
      setSelectedSources,
    })))

    expect(setSelectedSources).toHaveBeenCalledWith(new Set(['finance-src']))
  })

  test('drops video sources whose category is not selected', () => {
    const setSelectedVideoSources = vi.fn()
    renderHook(() => useNewsFilters(makeProps({
      videoData: staleVideoData,
      videoSourceSelectAll: false,
      selectedVideoSources: new Set(['crypto-chan', 'tech-chan']),
      selectedVideoCategories: new Set(['Technology']),
      setSelectedVideoSources,
    })))

    expect(setSelectedVideoSources).toHaveBeenCalledWith(new Set(['tech-chan']))
  })

  test('consistent state causes no setter call', () => {
    const setSelectedSources = vi.fn()
    const setSelectedVideoSources = vi.fn()
    renderHook(() => useNewsFilters(makeProps({
      newsData: staleNewsData,
      sourceSelectAll: false,
      selectedSources: new Set(['finance-src']),
      selectedCategories: new Set(['Finance']),
      videoData: staleVideoData,
      videoSourceSelectAll: false,
      selectedVideoSources: new Set(['tech-chan']),
      selectedVideoCategories: new Set(['Technology']),
      setSelectedSources,
      setSelectedVideoSources,
    })))

    expect(setSelectedSources).not.toHaveBeenCalled()
    expect(setSelectedVideoSources).not.toHaveBeenCalled()
  })
})

describe('useNewsFilters page reset', () => {
  test('resets currentPage to 1 if newsData reports fewer total_pages', () => {
    const setCurrentPage = vi.fn()
    renderHook(() => useNewsFilters(makeProps({
      currentPage: 5,
      newsData: { ...makeNewsData(1), total_pages: 2 },
      setCurrentPage,
    })))

    expect(setCurrentPage).toHaveBeenCalledWith(1)
  })

  test('resets videoPage to 1 if it exceeds videoTotalPages', () => {
    const setVideoPage = vi.fn()
    renderHook(() => useNewsFilters(makeProps({
      videoPage: 5,
      videoData: makeVideoData(10), // 1 page at pageSize 10
      setVideoPage,
    })))

    expect(setVideoPage).toHaveBeenCalledWith(1)
  })
})
