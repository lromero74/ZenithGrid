import { describe, test, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import React from 'react'

vi.mock('../contexts/VideoPlayerContext', () => ({
  useVideoPlayer: () => ({ isPlaying: false }),
}))

vi.mock('../contexts/ArticleReaderContext', () => ({
  useArticleReader: () => ({ isPlaying: false }),
}))

vi.mock('./news/hooks', () => ({
  useNewsData: vi.fn(),
  useArticleContent: vi.fn(),
  useNewsFilterState: vi.fn(),
  useNewsFilters: vi.fn(),
  useSeenStatus: vi.fn(),
  useTTSSync: vi.fn(),
}))

vi.mock('./news/components', () => ({
  NewsFilterBar: () => React.createElement('div', null, 'Filter bar'),
  ArticleSection: () => React.createElement('div', null, 'Article section'),
  VideoSection: () => React.createElement('div', null, 'Video section'),
  ArticlePreviewModal: () => null,
}))

vi.mock('../components/news/SourceSubscriptionsModal', () => ({
  SourceSubscriptionsModal: () => null,
}))

import News from './News'
import {
  useNewsData,
  useArticleContent,
  useNewsFilterState,
  useNewsFilters,
  useSeenStatus,
  useTTSSync,
} from './news/hooks'

const mockedUseNewsData = vi.mocked(useNewsData)
const mockedUseArticleContent = vi.mocked(useArticleContent)
const mockedUseNewsFilterState = vi.mocked(useNewsFilterState)
const mockedUseNewsFilters = vi.mocked(useNewsFilters)
const mockedUseSeenStatus = vi.mocked(useSeenStatus)
const mockedUseTTSSync = vi.mocked(useTTSSync)

function filterStateReturn(overrides: Record<string, unknown> = {}) {
  return {
    selectedSources: new Set<string>(),
    sourceSelectAll: true,
    setSelectedSources: vi.fn(),
    setSourceSelectAll: vi.fn(),
    toggleAllSources: vi.fn(),
    allSourcesSelected: true,
    selectedCategories: new Set<string>(),
    toggleCategory: vi.fn(),
    toggleAllCategories: vi.fn(),
    allCategoriesSelected: true,
    selectedVideoSources: new Set<string>(),
    videoSourceSelectAll: true,
    setSelectedVideoSources: vi.fn(),
    setVideoSourceSelectAll: vi.fn(),
    toggleAllVideoSources: vi.fn(),
    allVideoSourcesSelected: true,
    selectedVideoCategories: new Set<string>(),
    toggleVideoCategory: vi.fn(),
    toggleAllVideoCategories: vi.fn(),
    allVideoCategoriesSelected: true,
    seenFilter: 'all',
    setSeenFilter: vi.fn(),
    seenVideoFilter: 'all',
    setSeenVideoFilter: vi.fn(),
    fullArticlesOnly: false,
    setFullArticlesOnly: vi.fn(),
    currentPage: 1,
    setCurrentPage: vi.fn(),
    videoPage: 1,
    setVideoPage: vi.fn(),
    ...overrides,
  }
}

function newsFiltersReturn(overrides: Record<string, unknown> = {}) {
  return {
    toggleSource: vi.fn(),
    toggleVideoSource: vi.fn(),
    filteredVideos: [],
    paginatedVideos: [],
    videoTotalPages: 0,
    ...overrides,
  }
}

function newsDataState(overrides: Record<string, unknown> = {}) {
  return {
    newsData: undefined,
    videoData: undefined,
    newsLoading: false,
    videosLoading: false,
    newsError: null,
    videosError: null,
    newsFetching: false,
    videosFetching: false,
    refetchNews: vi.fn(),
    refetchVideos: vi.fn(),
    handleForceRefresh: vi.fn(),
    ...overrides,
  }
}

beforeEach(() => {
  localStorage.clear()
  mockedUseNewsFilterState.mockReturnValue(filterStateReturn() as ReturnType<typeof useNewsFilterState>)
  mockedUseNewsFilters.mockReturnValue(newsFiltersReturn() as ReturnType<typeof useNewsFilters>)
  mockedUseArticleContent.mockReturnValue({
    articleContent: null,
    articleContentLoading: false,
    readerModeEnabled: false,
    setReaderModeEnabled: vi.fn(),
    clearContent: vi.fn(),
  } as ReturnType<typeof useArticleContent>)
  mockedUseSeenStatus.mockReturnValue({
    markSeen: vi.fn(),
    bulkMarkSeen: vi.fn(),
  } as ReturnType<typeof useSeenStatus>)
  mockedUseTTSSync.mockReturnValue({
    isPlaying: false,
    stop: vi.fn(),
  } as ReturnType<typeof useTTSSync>)
})

describe('News page chrome', () => {
  test('keeps header and tab switcher visible while articles are loading', () => {
    mockedUseNewsData.mockReturnValue(newsDataState({
      newsLoading: true,
      videosLoading: false,
    }) as ReturnType<typeof useNewsData>)

    render(<News />)

    expect(screen.getByRole('heading', { name: 'News' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /articles/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /videos/i })).toBeInTheDocument()
    expect(screen.getByText(/loading crypto news/i)).toBeInTheDocument()
    expect(screen.queryByText('Article section')).not.toBeInTheDocument()
    expect(screen.queryByText('Filter bar')).not.toBeInTheDocument()
  })

  test('lets the user switch to videos while articles are still loading', async () => {
    const user = userEvent.setup()
    mockedUseNewsData.mockReturnValue(newsDataState({
      newsLoading: true,
      videosLoading: false,
    }) as ReturnType<typeof useNewsData>)

    render(<News />)
    await user.click(screen.getByRole('button', { name: /videos/i }))

    expect(screen.getByText('Video section')).toBeInTheDocument()
    expect(screen.getByText('Filter bar')).toBeInTheDocument()
    expect(screen.queryByText(/loading crypto news/i)).not.toBeInTheDocument()
  })

  test('keeps tabs visible when the articles feed fails', () => {
    mockedUseNewsData.mockReturnValue(newsDataState({
      newsError: new Error('boom'),
    }) as ReturnType<typeof useNewsData>)

    render(<News />)

    expect(screen.getByRole('button', { name: /articles/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /videos/i })).toBeInTheDocument()
    expect(screen.getByText(/failed to load articles/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
  })

  test('does not render the leftover All News heading', () => {
    mockedUseNewsData.mockReturnValue(newsDataState({
      newsData: {
        news: [],
        sources: [],
        cached_at: '2026-08-01T00:00:00Z',
        cache_expires_at: '2026-08-01T01:00:00Z',
        total_items: 0,
        page: 1,
        page_size: 50,
        total_pages: 0,
      },
    }) as ReturnType<typeof useNewsData>)

    render(<News />)

    expect(screen.getByRole('heading', { name: 'News' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /all news/i })).not.toBeInTheDocument()
    expect(screen.getByText('Filter bar')).toBeInTheDocument()
    expect(screen.getByText('Article section')).toBeInTheDocument()
  })

  test('names the icon-only Sources button', () => {
    mockedUseNewsData.mockReturnValue(newsDataState() as ReturnType<typeof useNewsData>)

    render(<News />)

    const sources = screen.getByRole('button', { name: 'Manage news sources' })
    expect(sources).toHaveAttribute('aria-label', 'Manage news sources')
  })
})

