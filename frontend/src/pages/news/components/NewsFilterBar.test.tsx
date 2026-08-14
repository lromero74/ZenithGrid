import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { NewsFilterBar } from './NewsFilterBar'
import type { NewsItem } from '../../../types/newsTypes'

const sampleArticle: NewsItem = {
  id: 1,
  title: 'BTC rallies',
  url: 'https://example.com/btc',
  source: 'coindesk',
  source_name: 'CoinDesk',
  published: '2026-08-01T00:00:00Z',
  summary: 'Summary',
  thumbnail: null,
  category: 'CryptoCurrency',
}

function renderBar(overrides: Partial<ComponentProps<typeof NewsFilterBar>> = {}) {
  return render(
    <NewsFilterBar
      activeTab="articles"
      seenFilter="all"
      setSeenFilter={vi.fn()}
      seenVideoFilter="all"
      setSeenVideoFilter={vi.fn()}
      setCurrentPage={vi.fn()}
      setVideoPage={vi.fn()}
      fullArticlesOnly={false}
      setFullArticlesOnly={vi.fn()}
      filteredNews={[sampleArticle]}
      filteredVideos={[]}
      bulkMarkSeen={vi.fn()}
      {...overrides}
    />,
  )
}

describe('NewsFilterBar tap targets', () => {
  test('gives All / Unread / Read / Broken and action buttons a 44px target', () => {
    renderBar()

    for (const name of ['All', 'Unread', 'Read', 'Broken', 'Full articles', 'Mark all read']) {
      expect(screen.getByRole('button', { name }).className).toContain('min-h-11')
    }
  })

  test('gives video filter and bulk-mark buttons a 44px target', () => {
    renderBar({
      activeTab: 'videos',
      filteredNews: [],
      filteredVideos: [{
        id: 10,
        title: 'Macro weekly',
        url: 'https://youtube.com/watch?v=abc',
        video_id: 'abc',
        source: 'yt1',
        source_name: 'Channel',
        channel_name: 'Channel',
        published: '2026-08-01T00:00:00Z',
        thumbnail: null,
        description: null,
        category: 'Finance',
      }],
    })

    for (const name of ['All', 'Unwatched', 'Watched', 'Mark all watched']) {
      expect(screen.getByRole('button', { name }).className).toContain('min-h-11')
    }
  })
})
