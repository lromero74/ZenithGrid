import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ArticlePreviewModal } from './ArticlePreviewModal'
import { NewsItem } from '../../../types/newsTypes'
import type { UseTTSSyncReturn } from '../../../hooks/useTTSSync'

const ttsStub = {
  isLoading: false,
  isPlaying: false,
  isPaused: false,
  isReady: false,
  error: null,
  words: [],
  currentWordIndex: -1,
  currentTime: 0,
  duration: 0,
  currentVoice: 'default',
  playbackRate: 1,
  volume: 1,
  getPlaybackState: () => ({ currentTime: 0, duration: 0 }),
  loadAndPlay: vi.fn(),
  play: vi.fn(),
  pause: vi.fn(),
  resume: vi.fn(),
  stop: vi.fn(),
  replay: vi.fn(),
  seekToWord: vi.fn(),
  seekToTime: vi.fn(),
  skipWords: vi.fn(),
  setVoice: vi.fn(),
  setRate: vi.fn(),
  setVolume: vi.fn(),
} as unknown as UseTTSSyncReturn

const baseArticle: NewsItem = {
  title: 'Markets rally on earnings',
  url: 'https://example.com/article',
  source: 'cnbc_business',
  source_name: 'CNBC',
  published: null,
  summary: 'Stocks rose broadly on Tuesday.',
  thumbnail: null,
  category: 'Business',
}

function renderModal(article: NewsItem) {
  return render(
    <ArticlePreviewModal
      previewArticle={article}
      readerModeEnabled={false}
      setReaderModeEnabled={vi.fn()}
      articleContent={null}
      articleContentLoading={false}
      articlePlainText=""
      tts={ttsStub}
      onClose={vi.fn()}
    />
  )
}

describe('ArticlePreviewModal scrape policy', () => {
  it('shows Reader Mode toggle and hint for scrape-allowed sources', () => {
    renderModal({ ...baseArticle, content_scrape_allowed: true })
    expect(screen.getByRole('button', { name: /reader mode/i })).toBeInTheDocument()
    expect(screen.getByText(/want to read the full article here/i)).toBeInTheDocument()
    expect(screen.queryByText(/full text isn't available/i)).not.toBeInTheDocument()
  })

  it('treats a missing flag as scrape-allowed', () => {
    renderModal(baseArticle)
    expect(screen.getByRole('button', { name: /reader mode/i })).toBeInTheDocument()
    expect(screen.getByText(/want to read the full article here/i)).toBeInTheDocument()
  })

  it('hides Reader Mode and explains publisher policy for summary-only sources', () => {
    renderModal({ ...baseArticle, content_scrape_allowed: false })
    expect(screen.queryByRole('button', { name: /reader mode/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/want to read the full article here/i)).not.toBeInTheDocument()
    const notice = screen.getByText(/full text isn't available/i)
    expect(notice).toBeInTheDocument()
    expect(notice.textContent).toMatch(/CNBC/)
    expect(screen.getByRole('link', { name: /website/i })).toHaveAttribute(
      'href',
      'https://example.com/article'
    )
  })

  it('names the close button and gives it a 44px target', () => {
    renderModal(baseArticle)
    const close = screen.getByRole('button', { name: 'Close preview' })
    expect(close.className).toMatch(/min-h-11/)
    expect(close.className).toMatch(/min-w-11/)
  })

  it('gives Reader Mode a 44px target', () => {
    renderModal({ ...baseArticle, content_scrape_allowed: true })
    expect(screen.getByRole('button', { name: /reader mode/i }).className).toContain('min-h-11')
  })
})

