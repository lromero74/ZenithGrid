/**
 * Article Reader Context for persistent TTS playback
 * Manages article playlist with voice cycling and caching
 */

import { createContext, useContext, useState, useCallback, useRef, useEffect, useMemo, ReactNode } from 'react'
import { authFetch } from '../services/api'
import { useTTSSync, WordTiming } from '../hooks/useTTSSync'
import { markdownToPlainText } from '../utils/newsHelpers'
import { isNetworkTtsError, isOffline, isTransientTtsError } from '../utils/ttsRetry'
import { isEditableHotkeyTarget, isMediaSpaceKey } from '../utils/mediaHotkeys'
import { registerArticleReader, stopVideoPlayer } from './mediaCoordinator'
import { devLog } from '../utils/devLog'
import {
  CHILD_VOICE_IDS,
  containsAdultContent,
  cycleIdsForSubscriptions,
  isEnglishCapableVoiceId,
  resolveEnglishArticleVoice,
  sanitizeVoiceCache,
} from '../constants/voices'

export interface ArticleItem {
  id?: number  // DB article ID (for TTS caching)
  title: string
  url: string
  source: string
  source_name: string
  published: string | null
  thumbnail: string | null
  summary: string | null
  category?: string
  content?: string  // Full article content (markdown)
  is_seen?: boolean
  has_issue?: boolean
}

interface ArticleVoiceCache {
  [articleUrl: string]: string  // Maps article URL to voice ID
}

interface ArticleReaderContextType {
  // Playlist state
  playlist: ArticleItem[]
  currentIndex: number
  isPlaying: boolean
  showMiniPlayer: boolean
  isExpanded: boolean
  currentArticle: ArticleItem | null

  // TTS state (proxied from useTTSSync)
  isLoading: boolean
  isPaused: boolean
  isReady: boolean
  error: string | null
  words: WordTiming[]
  currentWordIndex: number
  currentTime: number
  duration: number
  currentVoice: string
  playbackRate: number
  volume: number

  // Content state
  articleContent: string | null
  articleContentLoading: boolean
  isSummaryOnly: boolean

  // Voice cycling
  voiceCycleEnabled: boolean
  toggleVoiceCycle: () => void
  voiceEnabled: Record<string, boolean>
  setVoiceSubscription: (voiceId: string, enabled: boolean) => void

  // Continuous play
  continuousPlay: boolean
  setContinuousPlay: (enabled: boolean) => void

  // Offline wait (dead-zone guard): network errors freeze the playlist
  // instead of skipping. True while waiting for reconnection.
  isWaitingForConnection: boolean
  // Set when the wait expires (playlist paused) — cleared on next play/stop.
  offlineWaitMessage: string | null

  // Resume prompt
  pendingResume: TTSSession | null
  resumeSession: () => void
  dismissResume: () => void

  // Actions
  openArticle: (article: ArticleItem, allArticles?: ArticleItem[]) => void
  startPlaylist: (articles: ArticleItem[], startIndex?: number, startExpanded?: boolean, startContinuousPlay?: boolean, userInitiated?: boolean, retryBroken?: boolean) => void
  stopPlaylist: () => void
  playArticle: (index: number) => void
  nextArticle: () => void
  previousArticle: () => void
  retryArticle: () => void
  toggleExpanded: () => void
  closeMiniPlayer: () => void
  setExpanded: (expanded: boolean) => void

  // TTS actions (proxied)
  play: () => void
  pause: () => void
  resume: () => void
  stop: () => void
  replay: () => void
  seekToWord: (index: number) => void
  seekToTime: (time: number) => void
  skipWords: (count: number) => void
  setVoice: (voice: string) => void
  setRate: (rate: number) => void
  setVolume: (volume: number) => void
  setVolumeImmediate: (volume: number) => void

  // Direct audio access (for smooth progress bar animation)
  getPlaybackState: () => { currentTime: number; duration: number }

  // Voice cache
  getVoiceForArticle: (articleUrl: string) => string | null
}

const ArticleReaderContext = createContext<ArticleReaderContextType | null>(null)

// eslint-disable-next-line react-refresh/only-export-components
export function useArticleReader() {
  const context = useContext(ArticleReaderContext)
  if (!context) {
    throw new Error('useArticleReader must be used within ArticleReaderProvider')
  }
  return context
}

interface ArticleReaderProviderProps {
  children: ReactNode
}

// Storage keys
const VOICE_CACHE_KEY = 'article-reader-voice-cache'
const VOICE_CYCLE_ENABLED_KEY = 'article-reader-voice-cycle-enabled'
const TTS_SESSION_KEY = 'article-reader-session'

interface TTSSession {
  playlist: ArticleItem[]
  currentIndex: number
  timestamp: number
  continuousPlay: boolean
  currentTime?: number    // Playback position in seconds
  voice?: string          // Voice ID used for the current article
  playbackRate?: number   // Playback speed
}

// Offline wait bounds: a dead zone freezes the playlist (same article retried
// with backoff) but never loops forever — after OFFLINE_WAIT_MAX_MS the
// playlist pauses with a clear message. Poll delays: 5s, 10s, 20s, 40s, then
// 60s up to the cap (~13 attempts over 10 minutes).
const OFFLINE_WAIT_MAX_MS = 10 * 60 * 1000
const OFFLINE_POLL_BASE_MS = 5000
const OFFLINE_POLL_MAX_MS = 60000

export function ArticleReaderProvider({ children }: ArticleReaderProviderProps) {
  const [playlist, setPlaylist] = useState<ArticleItem[]>([])
  const [currentIndex, setCurrentIndex] = useState(0)
  const [isPlaying, setIsPlaying] = useState(false)
  const [showMiniPlayer, setShowMiniPlayer] = useState(false)
  const [isExpanded, setIsExpanded] = useState(false)
  const [articleContent, setArticleContent] = useState<string | null>(null)
  const [articleContentLoading, setArticleContentLoading] = useState(false)
  const [isSummaryOnly, setIsSummaryOnly] = useState(false)
  const [voiceCache, setVoiceCache] = useState<ArticleVoiceCache>({})
  const [voiceCycleEnabled, setVoiceCycleEnabled] = useState(true)
  const [voiceEnabled, setVoiceEnabled] = useState<Record<string, boolean>>({})
  const activeCycleIds = useMemo(
    () => cycleIdsForSubscriptions(voiceEnabled),
    [voiceEnabled],
  )
  const [continuousPlay, setContinuousPlay] = useState(true)
  const [pendingResume, setPendingResume] = useState<TTSSession | null>(null)

  const playlistRef = useRef<ArticleItem[]>([])
  const continuousPlayRef = useRef(true)
  const hasPlaybackStartedRef = useRef(false)  // Track if audio ever started for current article
  const wakeLockRef = useRef<WakeLockSentinel | null>(null)
  const keepaliveAudioRef = useRef<HTMLAudioElement | null>(null)
  const autoResumeTriggeredRef = useRef(false)
  const prefetchAbortRef = useRef<AbortController | null>(null)
  const retriedArticlesRef = useRef<Set<string>>(new Set())  // Track articles that already got a retry
  const retryBrokenRef = useRef(false)  // When true, don't skip has_issue articles during auto-advance
  const autoAdvanceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Offline wait (dead-zone guard) state + refs
  const [isWaitingForConnection, setIsWaitingForConnection] = useState(false)
  const [offlineWaitMessage, setOfflineWaitMessage] = useState<string | null>(null)
  const waitingRef = useRef(false)  // Mirror of isWaitingForConnection for callbacks
  const offlineArticleRef = useRef<{ article: ArticleItem; index: number } | null>(null)
  const offlineStartedAtRef = useRef(0)
  const offlineAttemptsRef = useRef(0)
  const ttsStatusRef = useRef({ isLoading: false, isPlaying: false })

  // Use TTS hook
  const tts = useTTSSync()

  // Snapshot of TTS status for the offline-wait poll timer (avoids stale closures)
  useEffect(() => {
    ttsStatusRef.current = { isLoading: tts.isLoading, isPlaying: tts.isPlaying }
  })

  // Enter the offline wait: the playlist position freezes — never advance,
  // never flag has_issue. Re-entry keeps the original expiry deadline.
  const enterOfflineWait = useCallback((article: ArticleItem, index: number) => {
    offlineArticleRef.current = { article, index }
    if (waitingRef.current) return
    waitingRef.current = true
    offlineStartedAtRef.current = Date.now()
    offlineAttemptsRef.current = 0
    setOfflineWaitMessage(null)
    setIsWaitingForConnection(true)
    devLog(`[TTS] Offline — waiting for connection on "${article.title}" (no skip, no flag)`)
  }, [])

  const exitOfflineWait = useCallback(() => {
    waitingRef.current = false
    offlineArticleRef.current = null
    setIsWaitingForConnection(false)
  }, [])

  // Retry THE SAME article (never the next one) after a reconnect signal.
  const retryWaitingArticle = useCallback(() => {
    const entry = offlineArticleRef.current
    if (!entry || !loadAndPlayRef.current) return
    tts.stop()
    loadAndPlayRef.current(entry.article, entry.index)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tts.stop])

  // Bound the wait: pause the playlist with a clear message instead of
  // retrying forever. The player stays visible so the user can press play.
  const expireOfflineWait = useCallback(() => {
    waitingRef.current = false
    offlineArticleRef.current = null
    tts.stop()
    setIsPlaying(false)
    setIsWaitingForConnection(false)
    setOfflineWaitMessage('No connection for 10 minutes — playlist paused. Press play to retry.')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tts.stop])

  // Keep refs in sync
  useEffect(() => {
    playlistRef.current = playlist
  }, [playlist])

  useEffect(() => {
    continuousPlayRef.current = continuousPlay
  }, [continuousPlay])

  // Keep a ref to the latest loadAndPlayArticle (for use in timeout callbacks)
  const loadAndPlayRef = useRef<typeof loadAndPlayArticle | null>(null)

  // Load voice cache and cycle preference from localStorage
  useEffect(() => {
    try {
      const savedCache = localStorage.getItem(VOICE_CACHE_KEY)
      if (savedCache) {
        const sanitized = sanitizeVoiceCache(JSON.parse(savedCache) || {})
        setVoiceCache(sanitized)
        localStorage.setItem(VOICE_CACHE_KEY, JSON.stringify(sanitized))
      }
      // Check if we've migrated the voice cycling setting (v1.20.6 fix)
      const migrated = localStorage.getItem('voice-cycle-migrated-v1206')
      if (!migrated) {
        // One-time migration: reset to true to fix stale 'false' values
        localStorage.setItem(VOICE_CYCLE_ENABLED_KEY, 'true')
        localStorage.setItem('voice-cycle-migrated-v1206', 'true')
        setVoiceCycleEnabled(true)
      } else {
        // Normal behavior: load from localStorage
        const savedCycleEnabled = localStorage.getItem(VOICE_CYCLE_ENABLED_KEY)
        if (savedCycleEnabled !== null) {
          setVoiceCycleEnabled(savedCycleEnabled === 'true')
        }
      }
    } catch {
      // Ignore localStorage errors
    }
  }, [])

  // Toggle voice cycling on/off
  const toggleVoiceCycle = useCallback(() => {
    setVoiceCycleEnabled(prev => {
      const newValue = !prev
      try {
        localStorage.setItem(VOICE_CYCLE_ENABLED_KEY, String(newValue))
      } catch {
        // Ignore localStorage errors
      }
      return newValue
    })
  }, [])

  useEffect(() => {
    authFetch('/api/news/tts/voice-subscriptions')
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (data?.voices && typeof data.voices === 'object') {
          setVoiceEnabled(data.voices)
        }
      })
      .catch(() => {})
  }, [])

  const setVoiceSubscription = useCallback((voiceId: string, enabled: boolean) => {
    setVoiceEnabled((prev) => ({ ...prev, [voiceId]: enabled }))
    authFetch('/api/news/tts/voice-subscriptions', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ voices: { [voiceId]: enabled } }),
    }).catch(() => {})
  }, [])

  // Save voice cache to localStorage
  const saveVoiceCache = useCallback((cache: ArticleVoiceCache) => {
    // Cap voice cache at 200 entries to prevent unbounded growth
    const keys = Object.keys(cache)
    if (keys.length > 200) {
      const trimmed: ArticleVoiceCache = {}
      for (const k of keys.slice(-200)) {
        trimmed[k] = cache[k]
      }
      cache = trimmed
    }
    setVoiceCache(cache)
    try {
      localStorage.setItem(VOICE_CACHE_KEY, JSON.stringify(cache))
    } catch {
      // Ignore localStorage errors
    }
  }, [])

  // Get voice for an article (from cache for display purposes)
  const getVoiceForArticle = useCallback((articleUrl: string): string | null => {
    const cached = voiceCache[articleUrl]
    return cached && isEnglishCapableVoiceId(cached) ? cached : null
  }, [voiceCache])

  // Get current article
  const currentArticle = playlist.length > 0 && currentIndex < playlist.length
    ? playlist[currentIndex]
    : null

  // Fetch article content
  const fetchArticleContent = useCallback(async (url: string): Promise<string | null> => {
    setArticleContentLoading(true)
    try {
      const response = await authFetch(`/api/news/article-content?url=${encodeURIComponent(url)}`)
      if (!response.ok) {
        throw new Error('Failed to fetch article')
      }
      const data = await response.json()
      if (data.success && data.content) {
        return data.content
      }
      return null
    } catch (err) {
      console.error('Failed to fetch article content:', err)
      return null
    } finally {
      setArticleContentLoading(false)
    }
  }, [])

  // Flag an article as having an issue (fire-and-forget)
  const flagArticleIssue = useCallback((articleId: number | undefined, hasIssue = true) => {
    if (!articleId) return
    authFetch('/api/news/article-issue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ article_id: articleId, has_issue: hasIssue }),
    }).catch(() => {})
  }, [])

  // Load and play an article
  // articleIndex is the position in the playlist (used for voice cycling)
  // overrideVoice: optional voice ID to use instead of cycling (for resume)
  // userInitiated: user explicitly clicked this article — show mini-player
  //   even if broken so they can see the retry button
  const loadAndPlayArticle = useCallback(async (
    article: ArticleItem, articleIndex: number, overrideVoice?: string, userInitiated?: boolean
  ) => {
    // Skip known-bad articles automatically during auto-advance.
    // When user explicitly clicked this article, show it so retry button is visible.
    // When retryBrokenRef is true (e.g., "Read All" from Broken filter), try them instead of skipping.
    if (article.has_issue && !userInitiated && !retryBrokenRef.current) {
      devLog(`[TTS] Skipping known-bad article: ${article.title}`)
      if (autoAdvanceTimerRef.current) clearTimeout(autoAdvanceTimerRef.current)
      autoAdvanceTimerRef.current = setTimeout(() => {
        autoAdvanceTimerRef.current = null
        if (articleIndex < playlistRef.current.length - 1) {
          if (loadAndPlayRef.current) {
            const nextIdx = articleIndex + 1
            setCurrentIndex(nextIdx)
            loadAndPlayRef.current(playlistRef.current[nextIdx], nextIdx)
          }
        } else {
          tts.stop()
          setIsPlaying(false)
        }
      }, 300)
      return
    }

    // Reset playback tracking for new article
    hasPlaybackStartedRef.current = false
    setIsSummaryOnly(false)

    // Determine voice: English-capable override (resume) > cycle > current voice.
    // A saved Nanami/Xiaoxiao id must not keep reading English articles.
    let voiceToUse = resolveEnglishArticleVoice(
      overrideVoice, articleIndex, voiceCycleEnabled, activeCycleIds,
    )

    // Single fetch — backend persists failures so we never re-fetch a failed URL
    let content = article.content
    if (!content) {
      // Dead-zone guard: while offline a null fetch proves nothing — wait for
      // reconnection instead of falling into the flag-and-skip paths below.
      if (isOffline()) {
        enterOfflineWait(article, articleIndex)
        return
      }
      content = await fetchArticleContent(article.url) || undefined
      if (!content && isOffline()) {
        enterOfflineWait(article, articleIndex)
        return
      }
    }

    // Mark article as seen when opened in reader mode (fire-and-forget)
    if (article.id) {
      authFetch('/api/news/seen', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content_type: 'article', content_id: article.id, seen: true }),
      }).catch(() => {})
    }

    // If no content AND no summary, flag as issue and skip
    if (!content && !article.summary) {
      // Dead-zone guard: don't flag an article just because the fetch failed offline.
      if (isOffline()) {
        enterOfflineWait(article, articleIndex)
        return
      }
      devLog(`[TTS] No content or summary for article: ${article.title}`)
      flagArticleIssue(article.id)
      article.has_issue = true
      if (autoAdvanceTimerRef.current) clearTimeout(autoAdvanceTimerRef.current)
      autoAdvanceTimerRef.current = setTimeout(() => {
        autoAdvanceTimerRef.current = null
        if (articleIndex < playlistRef.current.length - 1) {
          if (loadAndPlayRef.current) {
            const nextIdx = articleIndex + 1
            setCurrentIndex(nextIdx)
            loadAndPlayRef.current(playlistRef.current[nextIdx], nextIdx)
          }
        } else {
          tts.stop()
          setIsPlaying(false)
        }
      }, 2000)
      return
    }

    // Child voice content filter: if a child voice would read adult content,
    // skip to the next non-child voice in the cycle
    const textToCheck = content || article.summary || article.title || ''
    const currentVoiceId = voiceToUse || tts.currentVoice
    if (CHILD_VOICE_IDS.has(currentVoiceId) && containsAdultContent(textToCheck)) {
      if (voiceCycleEnabled) {
        // Find the next non-child voice in the cycle after this index
        for (let offset = 1; offset < activeCycleIds.length; offset++) {
          const candidate = activeCycleIds[(articleIndex + offset) % activeCycleIds.length]
          if (!CHILD_VOICE_IDS.has(candidate)) {
            voiceToUse = candidate
            break
          }
        }
      } else {
        // Manual voice selection — pick the default adult voice
        voiceToUse = 'aria'
      }
      devLog(`[TTS] Child voice skipped for adult content, using ${voiceToUse} instead`)
    }

    // Cache voice for display purposes
    if (voiceCycleEnabled && voiceToUse) {
      const newCache = { ...voiceCache, [article.url]: voiceToUse }
      saveVoiceCache(newCache)
    }

    if (content) {
      setIsSummaryOnly(false)
      setArticleContent(content)
      const plainText = markdownToPlainText(content)
      if (!plainText.trim()) {
        devLog(`[TTS] Empty readable text for article: ${article.title}`)
        flagArticleIssue(article.id)
        article.has_issue = true
        if (autoAdvanceTimerRef.current) clearTimeout(autoAdvanceTimerRef.current)
        autoAdvanceTimerRef.current = setTimeout(() => {
          autoAdvanceTimerRef.current = null
          if (articleIndex < playlistRef.current.length - 1) {
            if (loadAndPlayRef.current) {
              const nextIdx = articleIndex + 1
              setCurrentIndex(nextIdx)
              loadAndPlayRef.current(playlistRef.current[nextIdx], nextIdx)
            }
          } else {
            tts.stop()
            setIsPlaying(false)
          }
        }, 2000)
        return
      }
      // If content succeeded for a broken article, clear the has_issue flag
      if (userInitiated && article.has_issue) {
        flagArticleIssue(article.id, false)
        article.has_issue = false
      }
      // Pass voice and article ID for server-side TTS caching
      await tts.loadAndPlay(plainText, voiceToUse, article.id)
    } else if (article.summary) {
      // Content fetch failed — fall back to summary and flag as broken
      console.warn(`[TTS] Content extraction failed for "${article.title}", using summary`)
      setIsSummaryOnly(true)
      setArticleContent(article.summary)
      if (isOffline()) {
        // Dead-zone guard: the extraction failure may just be no connection —
        // try playback (its network error enters the wait) without flagging.
        enterOfflineWait(article, articleIndex)
      } else {
        flagArticleIssue(article.id)
        article.has_issue = true
      }
      await tts.loadAndPlay(article.summary, voiceToUse, article.id)
    }
  }, [voiceCycleEnabled, activeCycleIds, voiceCache, saveVoiceCache, fetchArticleContent, tts, flagArticleIssue, enterOfflineWait])

  // Keep loadAndPlayRef in sync so timeout callbacks always get the latest version
  useEffect(() => {
    loadAndPlayRef.current = loadAndPlayArticle
  }, [loadAndPlayArticle])

  // ===========================================================================
  // Playback Keep-Alive: Wake Lock + Silent Audio + Auto-Resume
  // Prevents iPad/mobile browsers from discarding the tab during TTS playback.
  // ===========================================================================

  // Acquire screen wake lock to signal active media use
  const acquireWakeLock = useCallback(async () => {
    try {
      if ('wakeLock' in navigator && !wakeLockRef.current) {
        wakeLockRef.current = await navigator.wakeLock.request('screen')
        wakeLockRef.current?.addEventListener('release', () => {
          wakeLockRef.current = null
        })
      }
    } catch {
      // Wake lock request can fail (low battery, unsupported, etc.)
    }
  }, [])

  const releaseWakeLock = useCallback(() => {
    try {
      wakeLockRef.current?.release()
    } catch { /* ignore */ }
    wakeLockRef.current = null
  }, [])

  // Acquire wake lock when playing, release when stopped
  useEffect(() => {
    if (isPlaying) {
      acquireWakeLock()
    } else {
      releaseWakeLock()
    }
    return () => releaseWakeLock()
  }, [isPlaying, acquireWakeLock, releaseWakeLock])

  // Re-acquire wake lock and keepalive audio when tab becomes visible.
  // Wake lock auto-releases on visibility:hidden; keepalive can get paused by iOS.
  useEffect(() => {
    const handleVisibility = () => {
      if (!document.hidden && isPlaying) {
        acquireWakeLock()
        // Re-start keepalive if iOS paused it while backgrounded
        const keepalive = keepaliveAudioRef.current
        if (keepalive && keepalive.paused && (tts.isLoading || (!tts.isPlaying && !tts.isPaused))) {
          keepalive.play().catch(() => {})
        }
      }
    }
    document.addEventListener('visibilitychange', handleVisibility)
    return () => document.removeEventListener('visibilitychange', handleVisibility)
  }, [isPlaying, acquireWakeLock, tts.isLoading, tts.isPlaying, tts.isPaused])

  // Create keepalive audio element (silent, looped) to prevent tab discard.
  // Browsers avoid killing tabs with active audio playback.
  useEffect(() => {
    // Generate a tiny silent WAV (0.5s, 8kHz, 8-bit mono)
    const sampleRate = 8000
    const numSamples = sampleRate * 0.5
    const buffer = new ArrayBuffer(44 + numSamples)
    const view = new DataView(buffer)
    const writeStr = (offset: number, str: string) => {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i))
    }
    writeStr(0, 'RIFF')
    view.setUint32(4, 36 + numSamples, true)
    writeStr(8, 'WAVE')
    writeStr(12, 'fmt ')
    view.setUint32(16, 16, true)
    view.setUint16(20, 1, true)
    view.setUint16(22, 1, true)
    view.setUint32(24, sampleRate, true)
    view.setUint32(28, sampleRate, true)
    view.setUint16(32, 1, true)
    view.setUint16(34, 8, true)
    writeStr(36, 'data')
    view.setUint32(40, numSamples, true)
    for (let i = 0; i < numSamples; i++) view.setUint8(44 + i, 128) // 128 = silence for 8-bit WAV
    const blob = new Blob([buffer], { type: 'audio/wav' })
    const url = URL.createObjectURL(blob)
    const audio = new Audio()
    audio.loop = true
    audio.volume = 0.01 // Near-silent (some browsers optimize away volume=0)
    keepaliveAudioRef.current = audio
    // Delay src assignment so React Strict Mode cleanup can prevent the load
    // (avoids ERR_FILE_NOT_FOUND when the blob URL is revoked during unmount)
    const srcTimer = setTimeout(() => { audio.src = url }, 0)
    return () => {
      clearTimeout(srcTimer)
      audio.pause()
      audio.removeAttribute('src')
      audio.load()
      URL.revokeObjectURL(url)
      keepaliveAudioRef.current = null
    }
  }, [])

  // Play keepalive audio during gaps between articles (no active TTS audio)
  useEffect(() => {
    const keepalive = keepaliveAudioRef.current
    if (!keepalive) return
    if (isPlaying && (tts.isLoading || (!tts.isPlaying && !tts.isPaused))) {
      // Gap between articles — play silence to maintain audio session
      keepalive.play().catch(() => {})
    } else {
      keepalive.pause()
    }
  }, [isPlaying, tts.isLoading, tts.isPlaying, tts.isPaused])

  // Persist TTS session to localStorage for auto-resume after tab kill.
  // Saves every 5s while playing to capture current position accurately.
  // Only saves a window around the current position to stay within localStorage quota.
  const SESSION_WINDOW = 50
  const saveSessionRef = useRef<() => void>(() => {})
  saveSessionRef.current = () => {
    if (!isPlaying || playlist.length === 0) return
    try {
      const windowStart = currentIndex
      const windowEnd = Math.min(playlist.length, currentIndex + SESSION_WINDOW + 1)
      const windowPlaylist = playlist.slice(windowStart, windowEnd).map(
        ({ id, title, url, source, source_name, published, thumbnail, summary, has_issue }) =>
          ({ id, title, url, source, source_name, published, thumbnail, summary, has_issue })
      )
      const currentArticleUrl = playlist[currentIndex]?.url
      const currentVoice = currentArticleUrl ? voiceCache[currentArticleUrl] : undefined
      const { currentTime } = tts.getPlaybackState()
      const session: TTSSession = {
        playlist: windowPlaylist,
        currentIndex: 0,
        timestamp: Date.now(),
        continuousPlay,
        currentTime,
        voice: currentVoice || tts.currentVoice,
        playbackRate: tts.playbackRate,
      }
      localStorage.setItem(TTS_SESSION_KEY, JSON.stringify(session))
    } catch { /* ignore quota errors */ }
  }
  useEffect(() => {
    if (!isPlaying) return
    // Save immediately on state changes, then every 5s for position updates
    saveSessionRef.current()
    const interval = setInterval(() => saveSessionRef.current(), 5000)
    return () => clearInterval(interval)
  }, [isPlaying, playlist, currentIndex, continuousPlay])

  // Check for saved TTS session on mount — show resume prompt instead of auto-resuming
  useEffect(() => {
    if (autoResumeTriggeredRef.current) return
    autoResumeTriggeredRef.current = true

    try {
      const saved = localStorage.getItem(TTS_SESSION_KEY)
      if (!saved) return

      // Clear session BEFORE showing prompt to prevent crash loops
      localStorage.removeItem(TTS_SESSION_KEY)

      const session: TTSSession = JSON.parse(saved)
      // Only offer resume if saved within last 10 minutes and has content
      if (Date.now() - session.timestamp > 10 * 60 * 1000 || session.playlist.length === 0) {
        return
      }

      devLog('[TTS] Found saved session:', session.playlist.length, 'articles, index', session.currentIndex)
      setPendingResume(session)
    } catch { /* ignore parse errors */ }
   
  }, []) // Mount only — intentionally omit deps

  // ===========================================================================

  // Start a new playlist
  const startPlaylist = useCallback((articles: ArticleItem[], startIndex: number = 0, startExpanded: boolean = false, startContinuousPlay: boolean = true, userInitiated: boolean = false, retryBroken: boolean = false) => {
    if (articles.length === 0) return
    // Stop video player if playing (mutually exclusive)
    stopVideoPlayer()
    // Clear any previous TTS state (error, loading, etc.) before showing mini player
    tts.stop()

    const clampedIndex = Math.min(Math.max(0, startIndex), articles.length - 1)
    retryBrokenRef.current = retryBroken
    exitOfflineWait()
    setOfflineWaitMessage(null)
    setPlaylist(articles)
    setCurrentIndex(clampedIndex)
    setIsPlaying(true)
    setShowMiniPlayer(true)
    setIsExpanded(startExpanded)
    setContinuousPlay(startContinuousPlay)

    // Load and play the first article (pass index for voice cycling)
    loadAndPlayArticle(articles[clampedIndex], clampedIndex, undefined, userInitiated || retryBroken)
  }, [loadAndPlayArticle, tts, exitOfflineWait])

  // Open a single article (expanded view) - optionally with surrounding articles for navigation
  // Single article click → continuous play OFF by default
  const openArticle = useCallback((article: ArticleItem, allArticles?: ArticleItem[]) => {
    // If this article is already loaded, just expand the mini-player
    if (showMiniPlayer && currentArticle?.url === article.url) {
      setIsExpanded(true)
      return
    }

    if (allArticles && allArticles.length > 0) {
      // Find the index of the clicked article in the full list
      const index = allArticles.findIndex(a => a.url === article.url)
      if (index >= 0) {
        startPlaylist(allArticles, index, true, false, true)
        return
      }
    }
    // Single article, create a one-item playlist
    startPlaylist([article], 0, true, false, true)
  }, [startPlaylist, showMiniPlayer, currentArticle?.url])

  // Stop playlist
  const stopPlaylist = useCallback(() => {
    // Cancel any pending auto-advance timer
    if (autoAdvanceTimerRef.current) {
      clearTimeout(autoAdvanceTimerRef.current)
      autoAdvanceTimerRef.current = null
    }
    // Cancel any in-flight prefetch
    if (prefetchAbortRef.current) {
      prefetchAbortRef.current.abort()
      prefetchAbortRef.current = null
    }
    tts.stop()
    setIsPlaying(false)
    setShowMiniPlayer(false)
    setArticleContent(null)
    exitOfflineWait()
    setOfflineWaitMessage(null)
    retriedArticlesRef.current.clear()
    retryBrokenRef.current = false
    // Clear saved session so auto-resume doesn't trigger after intentional stop
    try { localStorage.removeItem(TTS_SESSION_KEY) } catch { /* ignore */ }
  }, [tts, exitOfflineWait])

  // Register with media coordinator for mutual exclusion with video player
  useEffect(() => {
    return registerArticleReader(stopPlaylist)
  }, [stopPlaylist])

  // Play specific article in playlist (user-initiated selection)
  const playArticle = useCallback((index: number) => {
    if (index >= 0 && index < playlistRef.current.length) {
      tts.stop()
      exitOfflineWait()
      setOfflineWaitMessage(null)
      setCurrentIndex(index)
      loadAndPlayArticle(playlistRef.current[index], index, undefined, true)
    }
  }, [tts, loadAndPlayArticle, exitOfflineWait])

  // Go to next article
  const nextArticle = useCallback(() => {
    if (continuousPlayRef.current) {
      if (currentIndex < playlistRef.current.length - 1) {
        playArticle(currentIndex + 1)
      } else {
        // End of playlist
        stopPlaylist()
      }
    } else {
      // Continuous play OFF: stop playback but keep mini-player visible
      tts.stop()
      exitOfflineWait()
      setIsPlaying(false)
      // showMiniPlayer stays true so user can toggle continuous play or manually advance
    }
  }, [currentIndex, playArticle, stopPlaylist, tts, exitOfflineWait])

  // Go to previous article
  const previousArticle = useCallback(() => {
    if (currentIndex > 0) {
      playArticle(currentIndex - 1)
    }
  }, [currentIndex, playArticle])

  // Toggle expanded view
  const toggleExpanded = useCallback(() => {
    setIsExpanded(prev => !prev)
  }, [])

  // Close mini player
  const closeMiniPlayer = useCallback(() => {
    stopPlaylist()
  }, [stopPlaylist])

  // Track when TTS playback actually starts
  useEffect(() => {
    if (tts.isPlaying) {
      hasPlaybackStartedRef.current = true
    }
  }, [tts.isPlaying])

  // Media Session API — enables background playback + lock screen controls on mobile
  useEffect(() => {
    if (!('mediaSession' in navigator)) return
    const ms = navigator.mediaSession
    ms.setActionHandler('play', () => tts.resume())
    ms.setActionHandler('pause', () => tts.pause())
    ms.setActionHandler('nexttrack', () => nextArticle())
    ms.setActionHandler('previoustrack', () => previousArticle())
    return () => {
      ms.setActionHandler('play', null)
      ms.setActionHandler('pause', null)
      ms.setActionHandler('nexttrack', null)
      ms.setActionHandler('previoustrack', null)
    }
  }, [tts, nextArticle, previousArticle])

  // Update media session metadata when article changes
  useEffect(() => {
    if (!('mediaSession' in navigator)) return
    if (currentArticle && isPlaying) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: currentArticle.title,
        artist: currentArticle.source_name || 'Article Reader',
        album: 'BTC-Bot News',
      })
    } else if (!isPlaying) {
      navigator.mediaSession.metadata = null
    }
  }, [currentArticle, isPlaying])

  // Sync media session playback state
  useEffect(() => {
    if (!('mediaSession' in navigator)) return
    if (tts.isPlaying) {
      navigator.mediaSession.playbackState = 'playing'
    } else if (tts.isPaused) {
      navigator.mediaSession.playbackState = 'paused'
    } else {
      navigator.mediaSession.playbackState = 'none'
    }
  }, [tts.isPlaying, tts.isPaused])

  // Handle TTS ended - auto-advance to next article
  useEffect(() => {
    // Only auto-advance if:
    // 1. Context thinks we're playing
    // 2. Playback actually started at some point (prevents premature advance)
    // 3. TTS is now idle (not playing, paused, loading, or ready)
    // 4. Words were loaded (proves content was fetched)
    if (isPlaying && hasPlaybackStartedRef.current && !tts.isPlaying && !tts.isPaused && !tts.isLoading && !tts.isReady && tts.words.length > 0) {
      // Mark current article as seen (fire-and-forget)
      const article = playlistRef.current[currentIndex]
      if (article?.id) {
        authFetch('/api/news/seen', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ content_type: 'article', content_id: article.id, seen: true }),
        }).catch(() => {})
      }
      // Small delay before advancing to next article
      const timer = setTimeout(() => {
        nextArticle()
      }, 1500)
      return () => clearTimeout(timer)
    }
  }, [isPlaying, tts.isPlaying, tts.isPaused, tts.isLoading, tts.isReady, tts.words.length, nextArticle, currentIndex])

  // Auto-skip on TTS error: retry once for content issues, skip (don't
  // persist Broken) for Microsoft/busy blips — the client already retried.
  useEffect(() => {
    if (!isPlaying || !tts.error) return

    const article = playlistRef.current[currentIndex]
    if (!article) return

    // Dead-zone guard (checked FIRST): network errors freeze the playlist and
    // wait for reconnection — never advance currentIndex, never flag has_issue.
    if (isNetworkTtsError(tts.error) || isOffline()) {
      enterOfflineWait(article, currentIndex)
      return
    }

    const articleKey = article.url
    const transient = isTransientTtsError(tts.error)

    if (transient) {
      devLog(`[TTS] Transient error on "${article.title}": ${tts.error} — skipping without flagging`)
      const timer = setTimeout(() => {
        if (currentIndex < playlistRef.current.length - 1) {
          playArticle(currentIndex + 1)
        } else {
          stopPlaylist()
        }
      }, 1500)
      return () => clearTimeout(timer)
    }

    // First content failure: retry the article before flagging
    if (!retriedArticlesRef.current.has(articleKey)) {
      retriedArticlesRef.current.add(articleKey)
      devLog(`[TTS] Error on article "${article.title}": ${tts.error} — retrying...`)

      const timer = setTimeout(() => {
        tts.stop()
        if (loadAndPlayRef.current) {
          loadAndPlayRef.current(article, currentIndex)
        }
      }, 3000)

      return () => clearTimeout(timer)
    }

    // Second content failure: flag and skip
    devLog(`[TTS] Retry also failed for "${article.title}": ${tts.error} — flagging and skipping`)

    flagArticleIssue(article.id)
    article.has_issue = true

    const timer = setTimeout(() => {
      if (currentIndex < playlistRef.current.length - 1) {
        // Skip directly (even if continuous play is off — failures always skip)
        playArticle(currentIndex + 1)
      } else {
        stopPlaylist()
      }
    }, 4000)

    return () => clearTimeout(timer)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isPlaying, tts.error, currentIndex, enterOfflineWait])

  // Offline wait: retry THE SAME article on `online` events plus poll retries
  // with backoff. Bounded by OFFLINE_WAIT_MAX_MS (then the playlist pauses
  // with a message). Timers/listeners are cleaned up when waiting ends, on
  // stop, or on unmount.
  useEffect(() => {
    if (!isWaitingForConnection) return

    let timer: ReturnType<typeof setTimeout> | null = null
    const tick = () => {
      timer = null
      if (Date.now() - offlineStartedAtRef.current >= OFFLINE_WAIT_MAX_MS) {
        expireOfflineWait()
        return
      }
      const n = offlineAttemptsRef.current
      offlineAttemptsRef.current = n + 1
      const status = ttsStatusRef.current
      if (!isOffline() && !status.isLoading && !status.isPlaying) {
        retryWaitingArticle()
      }
      const delay = Math.min(OFFLINE_POLL_BASE_MS * 2 ** Math.min(n, 3), OFFLINE_POLL_MAX_MS)
      timer = setTimeout(tick, delay)
    }
    const onOnline = () => {
      retryWaitingArticle()
    }

    window.addEventListener('online', onOnline)
    timer = setTimeout(tick, OFFLINE_POLL_BASE_MS)
    return () => {
      window.removeEventListener('online', onOnline)
      if (timer) clearTimeout(timer)
    }
  }, [isWaitingForConnection, retryWaitingArticle, expireOfflineWait])

  // Leave the waiting state when a retry resolves: success (playing again),
  // or a non-network error (back to the normal retry/skip handling — a retry
  // always clears tts.error first, so this sees a fresh error value).
  useEffect(() => {
    if (!isWaitingForConnection) return
    if (tts.isPlaying) {
      exitOfflineWait()
    } else if (tts.error && !isNetworkTtsError(tts.error) && !isOffline()) {
      exitOfflineWait()
    }
  }, [isWaitingForConnection, tts.isPlaying, tts.error, exitOfflineWait])

  // P1: Prefetch next article's TTS while current article is playing
  useEffect(() => {
    if (!tts.isPlaying || !isPlaying) return

    const nextIdx = currentIndex + 1
    if (nextIdx >= playlistRef.current.length) return

    const nextArt = playlistRef.current[nextIdx]
    if (!nextArt?.id) return  // Need article_id for cache

    // Wait 5s so we don't compete with current article's load
    const timer = setTimeout(async () => {
      const nextVoice = resolveEnglishArticleVoice(
        undefined, nextIdx, voiceCycleEnabled, activeCycleIds,
      )

      try {
        prefetchAbortRef.current = new AbortController()

        // Fetch content if not already available
        let content = nextArt.content
        if (!content) {
          const resp = await authFetch(
            `/api/news/article-content?url=${encodeURIComponent(nextArt.url)}`,
            { signal: prefetchAbortRef.current.signal },
          )
          if (resp.ok) {
            const data = await resp.json()
            if (data.success && data.content) {
              content = data.content
              // Cache content on the article object for later use
              nextArt.content = content
            }
          }
        }

        if (!content) return

        const plainText = markdownToPlainText(content)
        if (!plainText.trim()) return
        const ratePercent = Math.round((tts.playbackRate - 1) * 100)
        const rateStr = ratePercent >= 0 ? `+${ratePercent}%` : `${ratePercent}%`

        await authFetch('/api/news/tts/prepare', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            text: plainText,
            voice: nextVoice || tts.currentVoice,
            rate: rateStr,
            article_id: nextArt.id,
          }),
          signal: prefetchAbortRef.current.signal,
        })
      } catch {
        // Abort or network error — ignore silently
      }
    }, 5000)

    return () => {
      clearTimeout(timer)
      if (prefetchAbortRef.current) {
        prefetchAbortRef.current.abort()
        prefetchAbortRef.current = null
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tts.isPlaying, isPlaying, currentIndex])

  const { isPlaying: ttsIsPlaying, isPaused: ttsIsPaused, isReady: ttsIsReady, pause: ttsPause, resume: ttsResume, play: ttsPlay } = tts

  // ESC to collapse; Space toggles listen when the reader is up
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isExpanded) {
        setIsExpanded(false)
        return
      }
      if (!showMiniPlayer || !isMediaSpaceKey(e) || isEditableHotkeyTarget(e.target)) return
      e.preventDefault()
      if (ttsIsPlaying) ttsPause()
      else if (ttsIsPaused) ttsResume()
      else if (ttsIsReady) ttsPlay()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [isExpanded, showMiniPlayer, ttsIsPlaying, ttsIsPaused, ttsIsReady, ttsPause, ttsResume, ttsPlay])

  // Resume a previously saved session (from pendingResume prompt)
  const resumeSession = useCallback(() => {
    if (!pendingResume) return
    const session = pendingResume
    setPendingResume(null)

    try {
      stopVideoPlayer()
      tts.stop()
      const idx = Math.min(session.currentIndex, session.playlist.length - 1)
      const article = session.playlist[idx]
      setPlaylist(session.playlist)
      setCurrentIndex(idx)
      setIsPlaying(true)
      setShowMiniPlayer(true)
      setContinuousPlay(session.continuousPlay ?? true)

      // Restore playback rate before loading
      if (session.playbackRate && session.playbackRate !== tts.playbackRate) {
        tts.setRate(session.playbackRate)
      }

      // Load the article with saved voice, then seek to saved position
      const savedTime = session.currentTime ?? 0
      if (loadAndPlayRef.current) {
        loadAndPlayRef.current(article, idx, session.voice).then(() => {
          if (savedTime > 0) {
            // Small delay to let audio buffer before seeking
            setTimeout(() => tts.seekToTime(savedTime), 500)
          }
        })
      }
    } catch (err) {
      console.error('[TTS] Resume failed:', err)
      setIsPlaying(false)
      setShowMiniPlayer(false)
    }
  }, [pendingResume, tts])

  // Dismiss the resume prompt
  const dismissResume = useCallback(() => {
    setPendingResume(null)
  }, [])

  // Regenerate TTS audio from existing text (content or summary) — no external fetch
  const retryArticle = useCallback(() => {
    const article = playlistRef.current[currentIndex]
    if (!article) return

    const text = article.content || articleContent || article.summary
    if (!text) return

    exitOfflineWait()
    setOfflineWaitMessage(null)
    setIsPlaying(true)

    const voiceToUse = resolveEnglishArticleVoice(
      undefined, currentIndex, voiceCycleEnabled, activeCycleIds,
    )

    const plainText = markdownToPlainText(text)
    tts.loadAndPlay(plainText, voiceToUse, article.id)
  }, [currentIndex, articleContent, voiceCycleEnabled, activeCycleIds, tts, exitOfflineWait])

  const value: ArticleReaderContextType = useMemo(() => ({
    // Playlist state
    playlist,
    currentIndex,
    isPlaying,
    showMiniPlayer,
    isExpanded,
    currentArticle,

    // TTS state
    isLoading: tts.isLoading,
    isPaused: tts.isPaused,
    isReady: tts.isReady,
    error: tts.error,
    words: tts.words,
    currentWordIndex: tts.currentWordIndex,
    currentTime: tts.currentTime,
    duration: tts.duration,
    currentVoice: tts.currentVoice,
    playbackRate: tts.playbackRate,
    volume: tts.volume,

    // Content state
    articleContent,
    articleContentLoading,
    isSummaryOnly,

    // Voice cycling
    voiceCycleEnabled,
    toggleVoiceCycle,
    voiceEnabled,
    setVoiceSubscription,

    // Continuous play
    continuousPlay,
    setContinuousPlay,

    // Offline wait (dead-zone guard)
    isWaitingForConnection,
    offlineWaitMessage,

    // Resume prompt
    pendingResume,
    resumeSession,
    dismissResume,

    // Actions
    openArticle,
    startPlaylist,
    stopPlaylist,
    playArticle,
    nextArticle,
    previousArticle,
    retryArticle,
    toggleExpanded,
    closeMiniPlayer,
    setExpanded: setIsExpanded,

    // TTS actions
    play: tts.play,
    pause: tts.pause,
    resume: tts.resume,
    stop: tts.stop,
    replay: tts.replay,
    seekToWord: tts.seekToWord,
    seekToTime: tts.seekToTime,
    skipWords: tts.skipWords,
    setVoice: tts.setVoice,
    setRate: tts.setRate,
    setVolume: tts.setVolume,
    setVolumeImmediate: tts.setVolumeImmediate,

    // Direct audio access
    getPlaybackState: tts.getPlaybackState,

    // Voice cache
    getVoiceForArticle,
    // currentTime/duration are deliberately excluded from the deps below: they
    // tick continuously during playback, and recomputing this context value (and
    // re-rendering every consumer) on every tick would be a perf regression. The
    // values here are snapshots; consumers needing live position use
    // getPlaybackState(). Every other tts.* field IS listed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [
    playlist, currentIndex, isPlaying, showMiniPlayer, isExpanded, currentArticle,
    tts.isLoading, tts.isPaused, tts.isReady, tts.error, tts.words,
    tts.currentWordIndex, tts.currentVoice, tts.playbackRate, tts.volume,
    // Note: tts.currentTime and tts.duration intentionally excluded — they update at 4Hz during
    // playback. Consumers needing real-time playback state should use tts.getPlaybackState() instead.
    articleContent, articleContentLoading, isSummaryOnly, voiceCycleEnabled, toggleVoiceCycle,
    voiceEnabled, setVoiceSubscription,
    continuousPlay, isWaitingForConnection, offlineWaitMessage,
    pendingResume, resumeSession, dismissResume,
    openArticle, startPlaylist, stopPlaylist, playArticle, nextArticle, previousArticle, retryArticle,
    toggleExpanded, closeMiniPlayer,
    tts.play, tts.pause, tts.resume, tts.stop, tts.replay,
    tts.seekToWord, tts.seekToTime, tts.skipWords, tts.setVoice, tts.setRate, tts.setVolume, tts.setVolumeImmediate,
    tts.getPlaybackState, getVoiceForArticle,
  ])

  return (
    <ArticleReaderContext.Provider value={value}>
      {children}
    </ArticleReaderContext.Provider>
  )
}
