/**
 * TTS retry / error classification.
 *
 * Microsoft Edge neural TTS fails open-ended (no audio, websocket drop, 503
 * saturation). Callers must retry those, and must NOT persist "Broken" on
 * articles for a service blip.
 */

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
