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
    readNext: true,
    setReadNext: vi.fn(),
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

describe('ArticleReaderMiniPlayer mini display toggle', () => {
  const tickerWords = [
    { text: 'Bitcoin', startTime: 0, endTime: 0.4 },
    { text: 'rallies', startTime: 0.4, endTime: 0.8 },
    { text: 'today', startTime: 0.8, endTime: 1.2 },
  ]

  beforeEach(() => {
    setReaderOverrides({})
    localStorage.clear()
  })

  function renderPlayer() {
    return render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
  }

  test('shows the article title by default, with no ticker', () => {
    renderPlayer()
    expect(screen.getByText('BTC rallies')).toBeTruthy()
    expect(screen.queryByTestId('mini-player-ticker')).toBeNull()
  })

  test('toggle switches to a text ticker with the spoken word highlighted', async () => {
    const user = userEvent.setup()
    setReaderOverrides({ words: tickerWords, currentWordIndex: 1 })
    renderPlayer()

    await user.click(screen.getByTitle('Show article text'))

    const ticker = screen.getByTestId('mini-player-ticker')
    expect(ticker).toBeTruthy()
    expect(screen.queryByText('BTC rallies')).toBeNull()
    const current = screen.getByText('rallies')
    expect(current.className).toContain('bg-yellow-500/40')
    expect(current.className).toContain('text-white')
    expect(screen.getByText('Bitcoin').className).not.toContain('bg-yellow-500/40')
    // Centering effect positions the strip via transform
    const strip = ticker.firstElementChild as HTMLElement
    expect(strip.style.transform).toContain('translateX')
  })

  test('toggle switches back to the title', async () => {
    const user = userEvent.setup()
    setReaderOverrides({ words: tickerWords, currentWordIndex: 0 })
    renderPlayer()

    await user.click(screen.getByTitle('Show article text'))
    expect(screen.getByTestId('mini-player-ticker')).toBeTruthy()
    await user.click(screen.getByTitle('Show title'))
    expect(screen.getByText('BTC rallies')).toBeTruthy()
    expect(screen.queryByTestId('mini-player-ticker')).toBeNull()
  })

  test('persists the choice and restores it on the next mount', async () => {
    const user = userEvent.setup()
    setReaderOverrides({ words: tickerWords, currentWordIndex: 0 })
    const first = renderPlayer()

    await user.click(screen.getByTitle('Show article text'))
    expect(localStorage.getItem('article-mini-player-display')).toBe('text')

    first.unmount()
    renderPlayer()
    expect(screen.getByTestId('mini-player-ticker')).toBeTruthy()
    expect(screen.queryByText('BTC rallies')).toBeNull()
  })

  test('falls back to the title in text mode when no words are loaded yet', () => {
    localStorage.setItem('article-mini-player-display', 'text')
    setReaderOverrides({ words: [], currentWordIndex: -1 })
    renderPlayer()
    expect(screen.getByText('BTC rallies')).toBeTruthy()
    expect(screen.queryByTestId('mini-player-ticker')).toBeNull()
  })

  test('ticker follows when the article changes mid-playback', () => {
    localStorage.setItem('article-mini-player-display', 'text')
    setReaderOverrides({ words: tickerWords, currentWordIndex: 0 })
    const { rerender } = renderPlayer()
    expect(screen.getByText('Bitcoin')).toBeTruthy()

    setReaderOverrides({
      words: [
        { text: 'Ethereum', startTime: 0, endTime: 0.4 },
        { text: 'dips', startTime: 0.4, endTime: 0.8 },
      ],
      currentWordIndex: 1,
    })
    rerender(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    expect(screen.getByText('Ethereum')).toBeTruthy()
    expect(screen.getByText('dips').className).toContain('bg-yellow-500/40')
    expect(screen.queryByText('Bitcoin')).toBeNull()
  })
})

describe('ArticleReaderMiniPlayer Read Next toggle', () => {
  beforeEach(() => {
    setReaderOverrides({})
  })

  test('toggle is labeled Read Next and flips the preference', async () => {
    const user = userEvent.setup()
    const setReadNext = vi.fn()
    setReaderOverrides({ readNext: true, setReadNext })
    render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    await user.click(screen.getByTitle('Read Next: ON'))
    expect(setReadNext).toHaveBeenCalledWith(false)
  })

  test('toggle shows OFF state when Read Next is disabled', () => {
    setReaderOverrides({ readNext: false })
    render(
      <MemoryRouter>
        <ArticleReaderMiniPlayer />
      </MemoryRouter>,
    )
    expect(screen.getByTitle('Read Next: OFF')).toBeTruthy()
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
