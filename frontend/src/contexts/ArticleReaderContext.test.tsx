/**
 * Offline-wait behavior for Read All (ArticleReaderContext).
 *
 * Dead-zone network failures must WAIT for reconnection (same article retried)
 * instead of spinning through the playlist and flagging articles as broken.
 */
import { describe, test, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, act } from '@testing-library/react'
import {
  ArticleReaderProvider,
  useArticleReader,
  type ArticleItem,
} from './ArticleReaderContext'

// ---- Controllable useTTSSync stub ----
const ttsState = {
  isLoading: false,
  isPlaying: false,
  isPaused: false,
  isReady: false,
  error: null as string | null,
  words: [] as never[],
  currentWordIndex: -1,
  currentTime: 0,
  duration: 0,
  currentVoice: 'aria',
  playbackRate: 1,
  volume: 1,
}

const ttsMocks = {
  loadAndPlay: vi.fn(async (_text: string, _voice?: string, _articleId?: number) => {}),
  stop: vi.fn(),
  play: vi.fn(),
  pause: vi.fn(),
  resume: vi.fn(),
  replay: vi.fn(),
  seekToWord: vi.fn(),
  seekToTime: vi.fn(),
  skipWords: vi.fn(),
  setVoice: vi.fn(),
  setRate: vi.fn(),
  setVolume: vi.fn(),
  setVolumeImmediate: vi.fn(),
}

vi.mock('../hooks/useTTSSync', () => ({
  useTTSSync: () => ({
    ...ttsState,
    getPlaybackState: () => ({ currentTime: 0, duration: 0 }),
    ...ttsMocks,
  }),
}))

vi.mock('../services/api', () => ({
  authFetch: vi.fn(),
}))

import { authFetch } from '../services/api'

function makeArticles(): ArticleItem[] {
  return [
    {
      id: 1,
      title: 'Article one',
      url: 'https://example.com/1',
      source: 'x',
      source_name: 'X',
      published: null,
      thumbnail: null,
      summary: 'Summary one.',
      content: 'Full text one.',
    },
    {
      id: 2,
      title: 'Article two',
      url: 'https://example.com/2',
      source: 'x',
      source_name: 'X',
      published: null,
      thumbnail: null,
      summary: 'Summary two.',
      content: 'Full text two.',
    },
  ]
}

// Fresh per test — loadAndPlayArticle mutates article.has_issue on flag paths.
let articles: ArticleItem[] = []

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let ctxRef: any = null

function Harness() {
  ctxRef = useArticleReader()
  return null
}

function articleIssueCalls() {
  return vi.mocked(authFetch).mock.calls.filter(([url]) =>
    typeof url === 'string' && url.includes('article-issue'),
  )
}

async function startPlaylist() {
  await act(async () => {
    ctxRef.startPlaylist(articles, 0, false, true)
  })
  await act(async () => {})
}

function setTtsError(error: string | null) {
  ttsState.error = error
}

describe('ArticleReaderContext offline wait', () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let rerender: any = null

  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    articles = makeArticles()
    Object.assign(ttsState, {
      isLoading: false,
      isPlaying: false,
      isPaused: false,
      isReady: false,
      error: null,
    })
    vi.mocked(authFetch).mockResolvedValue({ ok: true, json: async () => ({}) } as Response)
    // jsdom 30 ships a createObjectURL that crashes on real Blobs — always stub.
    // @ts-expect-error jsdom stub
    URL.createObjectURL = vi.fn(() => 'blob:mock')
    // @ts-expect-error jsdom stub
    URL.revokeObjectURL = vi.fn()
    // jsdom media stub: play() must return a promise for keepalive handling
    window.HTMLMediaElement.prototype.play = vi.fn(() => Promise.resolve()) as never
    window.HTMLMediaElement.prototype.pause = vi.fn() as never
    const res = render(
      <ArticleReaderProvider>
        <Harness />
      </ArticleReaderProvider>,
    )
    rerender = res.rerender
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  async function rerenderProvider() {
    await act(async () => {
      rerender(
        <ArticleReaderProvider>
          <Harness />
        </ArticleReaderProvider>,
      )
    })
  }

  test('network error enters waiting state: no advance, no flag', async () => {
    await startPlaylist()
    expect(ctxRef.currentIndex).toBe(0)

    setTtsError('Failed to fetch')
    await rerenderProvider()

    expect(ctxRef.isWaitingForConnection).toBe(true)
    expect(ctxRef.currentIndex).toBe(0)

    // Let time pass (past old skip/retry timers) — playlist must not advance
    // and the article must not be flagged as broken.
    await act(async () => {
      vi.advanceTimersByTime(30_000)
    })
    expect(ctxRef.currentIndex).toBe(0)
    expect(articleIssueCalls()).toHaveLength(0)
    expect(articles[0].has_issue).toBeFalsy()
  })

  test('reconnect retries THE SAME article, then waiting clears on success', async () => {
    await startPlaylist()
    setTtsError('Failed to fetch')
    await rerenderProvider()
    expect(ctxRef.isWaitingForConnection).toBe(true)

    const callsBefore = ttsMocks.loadAndPlay.mock.calls.length
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })

    expect(ttsMocks.loadAndPlay.mock.calls.length).toBeGreaterThan(callsBefore)
    // Every load attempt is for article one — never advanced to article two.
    for (const call of ttsMocks.loadAndPlay.mock.calls) {
      expect(call[0]).toBe('Full text one.')
      expect(call[2]).toBe(1)
    }
    expect(ctxRef.currentIndex).toBe(0)

    // Playback succeeds on reconnect → waiting clears.
    ttsState.isPlaying = true
    setTtsError(null)
    await rerenderProvider()
    expect(ctxRef.isWaitingForConnection).toBe(false)
  })

  test('content error keeps the old skip path (no waiting, retry then flag+advance)', async () => {
    await startPlaylist()
    setTtsError('This article has no readable text.')
    await rerenderProvider()

    expect(ctxRef.isWaitingForConnection).toBe(false)

    // First failure: same article retried (not skipped).
    const callsAfterFirst = ttsMocks.loadAndPlay.mock.calls.length
    await act(async () => {
      vi.advanceTimersByTime(3_000)
    })
    expect(ttsMocks.loadAndPlay.mock.calls.length).toBeGreaterThan(callsAfterFirst)
    expect(ctxRef.currentIndex).toBe(0)

    // Second failure: flagged and playlist advances. The retry clears the
    // error first (loadAndPlay sets error null) and then fails again.
    setTtsError(null)
    await rerenderProvider()
    setTtsError('This article has no readable text.')
    await rerenderProvider()
    await act(async () => {
      vi.advanceTimersByTime(4_000)
    })
    expect(articleIssueCalls().length).toBeGreaterThan(0)
    expect(ctxRef.currentIndex).toBe(1)
  })

  test('waiting expires with a clear message instead of looping forever', async () => {
    await startPlaylist()
    setTtsError('NetworkError when attempting to fetch resource.')
    await rerenderProvider()
    expect(ctxRef.isWaitingForConnection).toBe(true)

    await act(async () => {
      vi.advanceTimersByTime(11 * 60 * 1000)
    })

    expect(ctxRef.isWaitingForConnection).toBe(false)
    expect(ctxRef.isPlaying).toBe(false)
    expect(ctxRef.currentIndex).toBe(0)
    expect(articleIssueCalls()).toHaveLength(0)
    expect(typeof ctxRef.offlineWaitMessage).toBe('string')
    expect(ctxRef.offlineWaitMessage).toMatch(/10 minutes/i)
  })
})

describe('ArticleReaderContext Read Next', () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let rerender: any = null
  let three: ArticleItem[] = []

  function makeThree(): ArticleItem[] {
    return [1, 2, 3].map((n) => ({
      id: n,
      title: `Article ${n}`,
      url: `https://example.com/${n}`,
      source: 'x',
      source_name: 'X',
      published: null,
      thumbnail: null,
      summary: `Summary ${n}.`,
      content: `Full text ${n}.`,
    }))
  }

  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    localStorage.clear()
    three = makeThree()
    Object.assign(ttsState, {
      isLoading: false,
      isPlaying: false,
      isPaused: false,
      isReady: false,
      error: null,
    })
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    ;(ttsState as any).words = []
    vi.mocked(authFetch).mockResolvedValue({ ok: true, json: async () => ({}) } as Response)
    // @ts-expect-error jsdom stub
    URL.createObjectURL = vi.fn(() => 'blob:mock')
    // @ts-expect-error jsdom stub
    URL.revokeObjectURL = vi.fn()
    window.HTMLMediaElement.prototype.play = vi.fn(() => Promise.resolve()) as never
    window.HTMLMediaElement.prototype.pause = vi.fn() as never
    const res = render(
      <ArticleReaderProvider>
        <Harness />
      </ArticleReaderProvider>,
    )
    rerender = res.rerender
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  async function rerenderProvider() {
    await act(async () => {
      rerender(
        <ArticleReaderProvider>
          <Harness />
        </ArticleReaderProvider>,
      )
    })
  }

  // Simulate the current article finishing: playback had started (words
  // loaded, TTS playing), then TTS goes idle — the auto-advance effect
  // fires after its 1.5s delay.
  async function finishCurrentArticle() {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    ;(ttsState as any).words = [{ text: 'Full', startTime: 0, endTime: 0.1 }]
    ttsState.isPlaying = true
    await rerenderProvider()
    ttsState.isPlaying = false
    await rerenderProvider()
    await act(async () => {
      vi.advanceTimersByTime(1500)
    })
    await act(async () => {})
  }

  async function syncFilteredSet(items: ArticleItem[]) {
    await act(async () => {
      ctxRef.setFilteredSet(items)
    })
  }

  test('manual openArticle keeps Read Next on: finish advances to the next article', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[0], three)
    })
    expect(ctxRef.currentIndex).toBe(0)
    expect(ctxRef.readNext).toBe(true)

    await finishCurrentArticle()

    expect(ctxRef.currentIndex).toBe(1)
    const calls = ttsMocks.loadAndPlay.mock.calls
    expect(calls[calls.length - 1][0]).toBe('Full text 2.')
  })

  test('jump ahead re-anchors: finish ends the set, skipped articles are not replayed', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[0], three)
    })
    await act(async () => {
      ctxRef.playArticle(2)
    })
    expect(ctxRef.currentIndex).toBe(2)

    await finishCurrentArticle()

    expect(ctxRef.isPlaying).toBe(false)
    expect(ctxRef.showMiniPlayer).toBe(false)
    const texts = ttsMocks.loadAndPlay.mock.calls.map((c) => c[0])
    expect(texts).not.toContain('Full text 2.')
  })

  test('jump back re-anchors: finish advances to the article after the jumped-back one', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[2], three)
    })
    await act(async () => {
      ctxRef.playArticle(0)
    })
    expect(ctxRef.currentIndex).toBe(0)

    await finishCurrentArticle()

    expect(ctxRef.currentIndex).toBe(1)
    expect(ctxRef.currentArticle?.url).toBe(three[1].url)
  })

  test('finish on the last article of the set stops playback', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[2], three)
    })

    await finishCurrentArticle()

    expect(ctxRef.isPlaying).toBe(false)
    expect(ctxRef.showMiniPlayer).toBe(false)
  })

  test('Read All composition: enabling Read Next and starting at the first article advances on finish', async () => {
    await act(async () => {
      ctxRef.setReadNext(false)
    })
    expect(ctxRef.readNext).toBe(false)

    // The Read All button does exactly this pairing.
    await act(async () => {
      ctxRef.setReadNext(true)
      ctxRef.startPlaylist(three, 0, false, true)
    })
    expect(ctxRef.readNext).toBe(true)

    await finishCurrentArticle()
    expect(ctxRef.currentIndex).toBe(1)
  })

  test('Read Next off: finish stops playback but keeps the mini player visible', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[0], three)
    })
    await act(async () => {
      ctxRef.setReadNext(false)
    })

    await finishCurrentArticle()

    expect(ctxRef.currentIndex).toBe(0)
    expect(ctxRef.isPlaying).toBe(false)
    expect(ctxRef.showMiniPlayer).toBe(true)
  })

  test('Read Next persists: the setter writes localStorage and a fresh mount restores it', async () => {
    await act(async () => {
      ctxRef.setReadNext(false)
    })
    expect(localStorage.getItem('article-reader-read-next')).toBe('false')

    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    let ctx2: any = null
    function Harness2() {
      ctx2 = useArticleReader()
      return null
    }
    render(
      <ArticleReaderProvider>
        <Harness2 />
      </ArticleReaderProvider>,
    )
    expect(ctx2.readNext).toBe(false)
  })

  test('filter change re-anchors advance inside the new filtered set', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[0], three)
    })
    // Article 2 is filtered out while article 1 is playing.
    await syncFilteredSet([three[0], three[2]])

    await finishCurrentArticle()

    // The playlist adopts the new set, so "Now reading" stays truthful.
    expect(ctxRef.playlist).toHaveLength(2)
    expect(ctxRef.currentIndex).toBe(1)
    expect(ctxRef.currentArticle?.url).toBe(three[2].url)
  })

  test('current article filtered out: finish plays the first article of the new set', async () => {
    await syncFilteredSet(three)
    await act(async () => {
      ctxRef.openArticle(three[1], three)
    })
    await syncFilteredSet([three[0], three[2]])

    await finishCurrentArticle()

    expect(ctxRef.currentIndex).toBe(0)
    expect(ctxRef.currentArticle?.url).toBe(three[0].url)
    expect(ctxRef.isPlaying).toBe(true)
  })

  test('without a synced filtered set, finish advances within the playlist', async () => {
    await act(async () => {
      ctxRef.startPlaylist(three, 0, false, true)
    })

    await finishCurrentArticle()

    expect(ctxRef.currentIndex).toBe(1)
  })
})
