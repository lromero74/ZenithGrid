/**
 * localStorage persistence for the article reader's preferences and
 * voice cache. Extracted from ArticleReaderContext so the provider
 * stays focused on playback state.
 */
import { sanitizeVoiceCache } from '../../constants/voices'
import type { ArticleVoiceCache } from './types'

export const VOICE_CACHE_KEY = 'article-reader-voice-cache'
export const VOICE_CYCLE_ENABLED_KEY = 'article-reader-voice-cycle-enabled'
export const READ_NEXT_KEY = 'article-reader-read-next'

export interface StoredReaderPrefs {
  voiceCache: ArticleVoiceCache | null
  /** null = leave the caller's default in place */
  voiceCycleEnabled: boolean | null
  /** null = leave the caller's default in place */
  readNext: boolean | null
}

/**
 * Read the stored reader preferences, performing the one-time
 * voice-cycle migration and re-saving the sanitized voice cache,
 * exactly as the provider's original mount effect did.
 */
export function loadStoredReaderPrefs(): StoredReaderPrefs {
  const prefs: StoredReaderPrefs = { voiceCache: null, voiceCycleEnabled: null, readNext: null }
  try {
    const savedCache = localStorage.getItem(VOICE_CACHE_KEY)
    if (savedCache) {
      const sanitized = sanitizeVoiceCache(JSON.parse(savedCache) || {})
      prefs.voiceCache = sanitized
      localStorage.setItem(VOICE_CACHE_KEY, JSON.stringify(sanitized))
    }
    // Check if we've migrated the voice cycling setting (v1.20.6 fix)
    const migrated = localStorage.getItem('voice-cycle-migrated-v1206')
    if (!migrated) {
      // One-time migration: reset to true to fix stale 'false' values
      localStorage.setItem(VOICE_CYCLE_ENABLED_KEY, 'true')
      localStorage.setItem('voice-cycle-migrated-v1206', 'true')
      prefs.voiceCycleEnabled = true
    } else {
      // Normal behavior: load from localStorage
      const savedCycleEnabled = localStorage.getItem(VOICE_CYCLE_ENABLED_KEY)
      if (savedCycleEnabled !== null) {
        prefs.voiceCycleEnabled = savedCycleEnabled === 'true'
      }
    }
    const savedReadNext = localStorage.getItem(READ_NEXT_KEY)
    if (savedReadNext !== null) {
      prefs.readNext = savedReadNext === 'true'
    }
  } catch {
    // Ignore localStorage errors
  }
  return prefs
}

export function storeReadNext(enabled: boolean): void {
  try {
    localStorage.setItem(READ_NEXT_KEY, String(enabled))
  } catch {
    // Ignore localStorage errors
  }
}

export function storeVoiceCycleEnabled(enabled: boolean): void {
  try {
    localStorage.setItem(VOICE_CYCLE_ENABLED_KEY, String(enabled))
  } catch {
    // Ignore localStorage errors
  }
}

/** Cap the voice cache at 200 entries to prevent unbounded growth. */
export function trimVoiceCache(cache: ArticleVoiceCache): ArticleVoiceCache {
  const keys = Object.keys(cache)
  if (keys.length <= 200) return cache
  const trimmed: ArticleVoiceCache = {}
  for (const k of keys.slice(-200)) {
    trimmed[k] = cache[k]
  }
  return trimmed
}

export function storeVoiceCache(cache: ArticleVoiceCache): void {
  try {
    localStorage.setItem(VOICE_CACHE_KEY, JSON.stringify(cache))
  } catch {
    // Ignore localStorage errors
  }
}
