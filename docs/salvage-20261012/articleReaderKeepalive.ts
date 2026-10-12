/**
 * Playback Keep-Alive for the article reader: Wake Lock + Silent Audio.
 * Prevents iPad/mobile browsers from discarding the tab during TTS playback.
 *
 * Extracted verbatim from ArticleReaderContext (mechanical split, no behavior change).
 */

import { useCallback, useEffect, useRef } from 'react'

interface KeepaliveTtsSnapshot {
  isLoading: boolean
  isPlaying: boolean
  isPaused: boolean
}

export function useArticleReaderKeepalive(isPlaying: boolean, tts: KeepaliveTtsSnapshot): void {
  const wakeLockRef = useRef<WakeLockSentinel | null>(null)
  const keepaliveAudioRef = useRef<HTMLAudioElement | null>(null)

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
}
