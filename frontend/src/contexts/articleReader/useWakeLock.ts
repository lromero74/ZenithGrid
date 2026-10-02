import { useCallback, useEffect, useRef } from 'react'

// Holds a screen wake lock while `isPlaying` is true so iPad/mobile browsers do
// not discard the tab during TTS playback. Returns acquireWakeLock so the
// caller can re-acquire it when the tab becomes visible again (wake locks
// auto-release on visibility:hidden).
export function useWakeLock(isPlaying: boolean): () => Promise<void> {
  const wakeLockRef = useRef<WakeLockSentinel | null>(null)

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

  return acquireWakeLock
}
