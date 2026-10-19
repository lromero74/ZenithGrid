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
    ctxRef.startPlaylist(articles, 0, false, true, true)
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
