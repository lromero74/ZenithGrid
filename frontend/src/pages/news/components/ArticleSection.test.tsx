import { beforeEach, describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ArticleSection } from './ArticleSection'
import { NEWS_CATEGORIES } from '../../../types/newsTypes'
import type { NewsItem, NewsResponse } from '../../../types/newsTypes'

const readerState = vi.hoisted(() => ({
  isPlaying: false,
  currentArticle: null as { url: string; title: string } | null,
}))

const readerMocks = vi.hoisted(() => ({
  openArticle: vi.fn(),
  startPlaylist: vi.fn(),
  setReadNext: vi.fn(),
  setFilteredSet: vi.fn(),
}))

vi.mock('../../../contexts/ArticleReaderContext', () => ({
  useArticleReader: () => ({
    openArticle: readerMocks.openArticle,
    startPlaylist: readerMocks.startPlaylist,
    setReadNext: readerMocks.setReadNext,
    setFilteredSet: readerMocks.setFilteredSet,
    isPlaying: readerState.isPlaying,
    currentIndex: 0,
    playlist: [],
    currentArticle: readerState.currentArticle,
  }),
}))

const article: NewsItem = {
  id: 1,
  title: 'BTC rallies',
  url: 'https://example.com/btc',
  source: 'coindesk',
  source_name: 'CoinDesk',
  published: '2026-08-01T00:00:00Z',
  summary: 'Markets rose.',
  thumbnail: 'https://example.com/thumb.jpg',
  category: 'CryptoCurrency',
  is_seen: false,
}

const newsData: NewsResponse = {
  news: [article],
  sources: [{ id: 'coindesk', name: 'CoinDesk', website: 'https://coindesk.com', category: 'CryptoCurrency' }],
  cached_at: '2026-08-01T00:00:00Z',
  cache_expires_at: '2026-08-01T01:00:00Z',
  total_items: 1,
  page: 1,
  page_size: 50,
  total_pages: 1,
}

function renderSection(resetFilters = vi.fn()) {
  return render(
    <ArticleSection
      newsData={newsData}
      resetFilters={resetFilters}
      paginatedNews={[article]}
      selectedCategories={new Set(['CryptoCurrency'])}
      toggleCategory={vi.fn()}
      toggleAllCategories={vi.fn()}
      allCategoriesSelected={false}
      selectedSources={new Set(['coindesk'])}
      toggleSource={vi.fn()}
      toggleAllSources={vi.fn()}
      allSourcesSelected={false}
      seenFilter="all"
      currentPage={1}
      setCurrentPage={vi.fn()}
      totalPages={1}
      totalFilteredItems={1}
      pageSize={50}
      markSeen={vi.fn()}
      findArticle={vi.fn()}
    />,
  )
}

describe('ArticleSection mobile targets', () => {
  beforeEach(() => {
    readerState.isPlaying = false
    readerState.currentArticle = null
  })

  test('gives mark-as-read and open-in-new-tab 44px targets', () => {
    renderSection()

    expect(screen.getByRole('button', { name: 'Mark as read' }).className).toMatch(/min-h-11/)
    expect(screen.getByRole('button', { name: 'Mark as read' }).className).toMatch(/min-w-11/)
    expect(screen.getByRole('link', { name: 'Open on website' }).className).toMatch(/min-h-11/)
    expect(screen.getByRole('link', { name: 'Open on website' }).className).toMatch(/min-w-11/)
  })

  test('keeps the start-from dropdown inside the phone viewport', async () => {
    const user = userEvent.setup()
    renderSection()

    await user.click(screen.getByRole('button', { name: /start from article/i }))
    const panel = screen.getByText(/click to start reading from article/i).parentElement?.parentElement
    expect(panel?.className).toContain('min(20rem')
  })

  test('gives Find Reading a 44px target', () => {
    readerState.isPlaying = true
    readerState.currentArticle = { url: article.url, title: article.title }
    renderSection()
    expect(screen.getByTitle('Scroll to currently reading article').className).toContain('min-h-11')
  })
})

describe('ArticleSection empty-selection parity', () => {
  const emptyNewsData: NewsResponse = {
    ...newsData,
    news: [],
    total_items: 0,
    total_pages: 1,
  }

  function renderEmptySelection() {
    return render(
      <ArticleSection
        newsData={emptyNewsData}
        paginatedNews={[]}
        selectedCategories={new Set()}
        toggleCategory={vi.fn()}
        toggleAllCategories={vi.fn()}
        allCategoriesSelected={false}
        selectedSources={new Set()}
        toggleSource={vi.fn()}
        toggleAllSources={vi.fn()}
        allSourcesSelected={false}
        seenFilter="all"
        currentPage={1}
        setCurrentPage={vi.fn()}
        totalPages={1}
        totalFilteredItems={0}
        pageSize={50}
        markSeen={vi.fn()}
        findArticle={vi.fn()}
        resetFilters={vi.fn()}
      />,
    )
  }

  test('shows the full source list when no sources are selected', () => {
    renderEmptySelection()

    // Source pills stay visible so the user can pick a handful back.
    // (Both filter rows render an "All" toggle, so expect two of them.)
    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'All' })).toHaveLength(2)
  })

  test('matches categories: empty selection keeps every option visible', () => {
    renderEmptySelection()

    // Categories render from the NEWS_CATEGORIES constant regardless of
    // selection; sources must behave the same way.
    NEWS_CATEGORIES.forEach((category) => {
      expect(screen.getByRole('button', { name: category })).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
  })

  test('empty grid still offers Show all sources', () => {
    renderEmptySelection()

    expect(screen.getByText('No news articles found')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Show all sources' })).toBeInTheDocument()
  })
})

describe('ArticleSection category narrows source pills', () => {
  const multiSourceData: NewsResponse = {
    ...newsData,
    sources: [
      { id: 'coindesk', name: 'CoinDesk', website: 'https://coindesk.com',
        category: 'CryptoCurrency' },
      { id: 'ft', name: 'FT', website: 'https://ft.com', category: 'Finance' },
      { id: 'techcrunch', name: 'TechCrunch', website: 'https://techcrunch.com',
        category: 'Technology' },
    ],
  }

  function renderNarrowed(selectedCategories: Set<string>, allSelected: boolean) {
    return render(
      <ArticleSection
        newsData={multiSourceData}
        paginatedNews={[article]}
        selectedCategories={selectedCategories}
        toggleCategory={vi.fn()}
        toggleAllCategories={vi.fn()}
        allCategoriesSelected={allSelected}
        selectedSources={new Set(['coindesk'])}
        toggleSource={vi.fn()}
        toggleAllSources={vi.fn()}
        allSourcesSelected={false}
        seenFilter="all"
        currentPage={1}
        setCurrentPage={vi.fn()}
        totalPages={1}
        totalFilteredItems={1}
        pageSize={50}
        markSeen={vi.fn()}
        findArticle={vi.fn()}
        resetFilters={vi.fn()}
      />,
    )
  }

  test('selecting CryptoCurrency narrows sources to crypto sources only', () => {
    renderNarrowed(new Set(['CryptoCurrency']), false)

    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'FT' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'TechCrunch' })).not.toBeInTheDocument()
  })

  test('several selected categories keep each matching source', () => {
    renderNarrowed(new Set(['CryptoCurrency', 'Finance']), false)

    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'FT' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'TechCrunch' })).not.toBeInTheDocument()
  })

  test('clearing the categories restores every source', () => {
    renderNarrowed(new Set(), false)

    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'FT' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'TechCrunch' })).toBeInTheDocument()
  })

  test('all categories selected shows every source', () => {
    renderNarrowed(new Set(NEWS_CATEGORIES), true)

    expect(screen.getByRole('button', { name: 'CoinDesk' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'FT' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'TechCrunch' })).toBeInTheDocument()
  })

  test('category pills stay fully visible while sources narrow', () => {
    renderNarrowed(new Set(['CryptoCurrency']), false)

    NEWS_CATEGORIES.forEach((category) => {
      expect(screen.getByRole('button', { name: category })).toBeInTheDocument()
    })
  })
})

describe('ArticleSection Read All wiring', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    readerState.isPlaying = false
    readerState.currentArticle = null
  })

  test('syncs the filtered set into the reader and Read All enables Read Next', async () => {
    const user = userEvent.setup()
    renderSection()

    // The section keeps the reader's filtered set in sync with what it shows.
    expect(readerMocks.setFilteredSet).toHaveBeenCalled()
    const synced = readerMocks.setFilteredSet.mock.calls[readerMocks.setFilteredSet.mock.calls.length - 1][0]
    expect(synced.map((a: { url: string }) => a.url)).toEqual([article.url])

    await user.click(screen.getByRole('button', { name: 'Read All' }))
    expect(readerMocks.setReadNext).toHaveBeenCalledWith(true)
    expect(readerMocks.startPlaylist).toHaveBeenCalledWith(
      expect.any(Array), 0, false, false, false,
    )
  })
})

describe('ArticleSection reset filters', () => {
  test('Reset filters button restores defaults in one click', async () => {
    const user = userEvent.setup()
    const resetFilters = vi.fn()
    renderSection(resetFilters)

    await user.click(screen.getByRole('button', { name: 'Reset filters' }))

    expect(resetFilters).toHaveBeenCalledTimes(1)
  })
})
