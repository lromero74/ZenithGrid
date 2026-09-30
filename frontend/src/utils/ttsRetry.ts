/**
 * TTS retry / error classification.
 *
 * Microsoft Edge neural TTS fails open-ended (no audio, websocket drop, 503
 * saturation). Callers must retry those, and must NOT persist "Broken" on
 * articles for a service blip.
 */

/**
 * Stable error surfaced when TTS fails because the device has no connection.
 * useTTSSync normalizes dead-zone fetch TypeErrors to this message so the
 * article reader can tell "offline" apart from bad content / busy service.
 */
export const NETWORK_TTS_ERROR_MESSAGE = 'Network unavailable. Waiting for connection.'

/** True when the browser reports no network connection. */
export function isOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false
}

/**
 * True for network-layer failures (dead zones, airplane mode, dropped wifi).
 * Covers the fetch TypeError each engine throws with no connection:
 * Chrome "Failed to fetch", Firefox "NetworkError...", Safari "Load failed".
 * Must stay disjoint from isTransientTtsError: network errors WAIT for
 * reconnection, they must never take the skip-after-1.5s path.
 */
export function isNetworkTtsError(message: string | null | undefined): boolean {
  if (!message) return false
  const m = message.toLowerCase()
  return (
    m.includes('failed to fetch')
    || m.includes('networkerror')
    || m.includes('load failed')
    || m.includes('network request failed')
    || m.includes('network unavailable')
    || m.includes('waiting for connection')
    || m.includes('no internet')
    || m.includes('offline')
    || m.includes('err_internet')
    || m.includes('err_network')
  )
}

export function isRetryableTtsStatus(status: number): boolean {
  return status === 429 || status === 500 || status === 503
}

export function ttsErrorMessageForStatus(status: number): string {
  if (status === 429 || status === 503) {
    return 'Speech service is busy. Try again in a moment.'
  }
  if (status === 400 || status === 422) {
    return 'This article has no readable text.'
  }
  if (status === 500) {
    return 'Speech generation failed. Try again.'
  }
  return `TTS request failed: ${status}`
}

export function isTransientTtsError(message: string | null | undefined): boolean {
  if (!message) return false
  const m = message.toLowerCase()
  return (
    m.includes('timed out')
    || m.includes('busy')
    || m.includes('try again')
    || m.includes('speech service')
    || m.includes('speech generation failed')
    || m.includes('tts request failed: 503')
    || m.includes('tts request failed: 429')
    || m.includes('tts request failed: 500')
  )
}
