import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { ArticleReaderMiniPlayer } from './ArticleReaderMiniPlayer'

const article = {
  id: 1,
  title: 'BTC rallies',
  url: 'https://example.com/btc',
  source: 'coindesk',
  source_name: 'CoinDesk',
  published: '2026-08-01T00:00:00Z',
  thumbnail: null,
  summary: 'Markets rose.',
  category: 'CryptoCurrency',
}

vi.mock('../../contexts/ArticleReaderContext', () => ({
  useArticleReader: () => ({
    playlist: [article],
    currentIndex: 0,
    isPlaying: true,
    showMiniPlayer: true,
    isExpanded: false,
    setExpanded: vi.fn(),
    currentArticle: article,
    isLoading: false,
    isPaused: false,
    isReady: true,
    error: null,
    words: [],
    currentWordIndex: -1,
    currentTime: 0,
    duration: 0,
    currentVoice: 'en-US-AriaNeural',
    playbackRate: 1,
    articleContent: '',
    articleContentLoading: false,
    isSummaryOnly: false,
    voiceCycleEnabled: true,
    toggleVoiceCycle: vi.fn(),
    voiceEnabled: {},
    setVoiceSubscription: vi.fn(),
    continuousPlay: true,
    setContinuousPlay: vi.fn(),
    pendingResume: null,
    resumeSession: vi.fn(),
    dismissResume: vi.fn(),
    nextArticle: vi.fn(),
    previousArticle: vi.fn(),
    closeMiniPlayer: vi.fn(),
    playArticle: vi.fn(),
    retryArticle: vi.fn(),
    play: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
    replay: vi.fn(),
    seekToWord: vi.fn(),
    seekToTime: vi.fn(),
    getPlaybackState: () => ({ currentTime: 0, duration: 0 }),
    setVoice: vi.fn(),
    setRate: vi.fn(),
    volume: 1,
    setVolume: vi.fn(),
    setVolumeImmediate: vi.fn(),
  }),
}))

describe('ArticleReaderMiniPlayer queue menu', () => {
  test('keeps the reading queue inside a phone viewport', async () => {
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    await user.click(screen.getByTitle('Reading queue'))
    const panel = screen.getByText(/reading queue \(1 articles\)/i).parentElement?.parentElement
    expect(panel?.className).toContain('min(20rem')
  })
})
