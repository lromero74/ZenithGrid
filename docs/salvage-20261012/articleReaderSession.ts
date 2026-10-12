/**
 * TTS session persistence for the article reader: snapshot building plus the
 * localStorage save/load/clear helpers used for auto-resume after a tab kill.
 *
 * Extracted verbatim from ArticleReaderContext (mechanical split, no behavior change).
 */

import type { ArticleItem } from './ArticleReaderContext'
import { devLog } from '../utils/devLog'

export interface TTSSession {
  playlist: ArticleItem[]
  currentIndex: number
  timestamp: number
  continuousPlay: boolean
  currentTime?: number    // Playback position in seconds
  voice?: string          // Voice ID used for the current article
  playbackRate?: number   // Playback speed
}

export const TTS_SESSION_KEY = 'article-reader-session'

// Only saves a window around the current position to stay within localStorage quota.
export const SESSION_WINDOW = 50

// Resume offers expire after 10 minutes.
const RESUME_MAX_AGE_MS = 10 * 60 * 1000

export interface SessionSnapshotInput {
  playlist: ArticleItem[]
  currentIndex: number
  continuousPlay: boolean
  voiceCache: Record<string, string>
  currentTime: number
  currentVoice: string
  playbackRate: number
}

export function buildSessionSnapshot(input: SessionSnapshotInput): TTSSession {
  const { playlist, currentIndex, continuousPlay } = input
  const windowStart = currentIndex
  const windowEnd = Math.min(playlist.length, currentIndex + SESSION_WINDOW + 1)
  const windowPlaylist = playlist.slice(windowStart, windowEnd).map(
    ({ id, title, url, source, source_name, published, thumbnail, summary, has_issue }) =>
      ({ id, title, url, source, source_name, published, thumbnail, summary, has_issue }),
  )
  const currentArticleUrl = playlist[currentIndex]?.url
  const currentVoice = currentArticleUrl ? input.voiceCache[currentArticleUrl] : undefined
  const session: TTSSession = {
    playlist: windowPlaylist,
    currentIndex: 0,
    timestamp: Date.now(),
    continuousPlay,
    currentTime: input.currentTime,
    voice: currentVoice || input.currentVoice,
    playbackRate: input.playbackRate,
  }
  return session
}

export function saveSessionSnapshot(session: TTSSession): void {
  try {
    localStorage.setItem(TTS_SESSION_KEY, JSON.stringify(session))
  } catch { /* ignore quota errors */ }
}

// Read a saved session for the resume prompt. Clears the stored session BEFORE
// returning it to prevent crash loops. Returns null when missing, stale, or invalid.
export function loadPendingSession(): TTSSession | null {
  try {
    const saved = localStorage.getItem(TTS_SESSION_KEY)
    if (!saved) return null

    // Clear session BEFORE showing prompt to prevent crash loops
    localStorage.removeItem(TTS_SESSION_KEY)

    const session: TTSSession = JSON.parse(saved)
    // Only offer resume if saved within last 10 minutes and has content
    if (Date.now() - session.timestamp > RESUME_MAX_AGE_MS || session.playlist.length === 0) {
      return null
    }

    devLog('[TTS] Found saved session:', session.playlist.length, 'articles, index', session.currentIndex)
    return session
  } catch { /* ignore parse errors */ return null }
}

export function clearSavedSession(): void {
  try { localStorage.removeItem(TTS_SESSION_KEY) } catch { /* ignore */ }
}
