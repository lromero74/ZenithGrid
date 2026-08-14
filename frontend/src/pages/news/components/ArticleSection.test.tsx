import { beforeEach, describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ArticleSection } from './ArticleSection'
import type { NewsItem, NewsResponse } from '../../../types/newsTypes'

const readerState = vi.hoisted(() => ({
  isPlaying: false,
  currentArticle: null as { url: string; title: string } | null,
}))

vi.mock('../../../contexts/ArticleReaderContext', () => ({
  useArticleReader: () => ({
    openArticle: vi.fn(),
    startPlaylist: vi.fn(),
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

function renderSection() {
  return render(
    <ArticleSection
      newsData={newsData}
      filteredNews={[article]}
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

