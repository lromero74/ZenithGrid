import { describe, test, expect, vi, beforeEach } from 'vitest'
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

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let mockReaderOverrides: Record<string, any> = {}

vi.mock('../../contexts/ArticleReaderContext', () => ({
  useArticleReader: () => ({
    isWaitingForConnection: false,
    offlineWaitMessage: null,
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
    ...mockReaderOverrides,
  }),
}))

export function setReaderOverrides(overrides: Record<string, unknown>) {
  mockReaderOverrides = overrides as Record<string, never>
}

describe('ArticleReaderMiniPlayer engine badge', () => {
  beforeEach(() => {
    setReaderOverrides({})
  })

  function renderPlayer() {
    return render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
  }

  test('shows an On-device badge for the local engine', () => {
    setReaderOverrides({ engine: 'local' })
    renderPlayer()
    expect(screen.getByText('On-device')).toBeTruthy()
    expect(screen.queryByText('Cloud')).toBeNull()
  })

  test('shows a Cloud badge for the edge engine', () => {
    setReaderOverrides({ engine: 'edge' })
    renderPlayer()
    expect(screen.getByText('Cloud')).toBeTruthy()
  })

  test('shows no badge when the engine is absent', () => {
    renderPlayer()
    expect(screen.queryByText('Cloud')).toBeNull()
    expect(screen.queryByText('On-device')).toBeNull()
  })
})

describe('ArticleReaderMiniPlayer offline wait', () => {
  beforeEach(() => {
    setReaderOverrides({})
  })

  test('shows a waiting state instead of an error retry while offline', () => {
    setReaderOverrides({
      isWaitingForConnection: true,
      error: 'Network unavailable. Waiting for connection.',
    })
    render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    expect(screen.getAllByText(/waiting for connection/i).length).toBeGreaterThan(0)
  })

  test('shows the expiry message after the wait is bounded', () => {
    setReaderOverrides({
      isWaitingForConnection: false,
      offlineWaitMessage: 'No connection for 10 minutes — playlist paused. Press play to retry.',
    })
    render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    expect(screen.getByText(/no connection for 10 minutes/i)).toBeTruthy()
  })
})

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
