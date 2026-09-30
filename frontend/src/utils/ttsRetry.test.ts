import { describe, expect, it } from 'vitest'
import {
  isNetworkTtsError,
  isRetryableTtsStatus,
  isTransientTtsError,
  NETWORK_TTS_ERROR_MESSAGE,
  ttsErrorMessageForStatus,
} from './ttsRetry'

describe('isRetryableTtsStatus', () => {
  it('retries busy and server errors', () => {
    expect(isRetryableTtsStatus(429)).toBe(true)
    expect(isRetryableTtsStatus(500)).toBe(true)
    expect(isRetryableTtsStatus(503)).toBe(true)
  })

  it('does not retry client validation errors', () => {
    expect(isRetryableTtsStatus(400)).toBe(false)
    expect(isRetryableTtsStatus(401)).toBe(false)
    expect(isRetryableTtsStatus(404)).toBe(false)
    expect(isRetryableTtsStatus(422)).toBe(false)
  })
})

describe('ttsErrorMessageForStatus', () => {
  it('maps 503 to a recoverable busy message', () => {
    expect(ttsErrorMessageForStatus(503)).toMatch(/busy/i)
  })

  it('maps 422 to a readable-text message', () => {
    expect(ttsErrorMessageForStatus(422)).toMatch(/readable text/i)
  })

  it('falls back to the status for unknown codes', () => {
    expect(ttsErrorMessageForStatus(418)).toBe('TTS request failed: 418')
  })
})

describe('isNetworkTtsError', () => {
  it('classifies dead-zone fetch TypeErrors as network errors', () => {
    // Chrome / Firefox / Safari messages for a failed fetch with no connection
    expect(isNetworkTtsError('Failed to fetch')).toBe(true)
    expect(isNetworkTtsError('NetworkError when attempting to fetch resource.')).toBe(true)
    expect(isNetworkTtsError('Load failed')).toBe(true)
    expect(isNetworkTtsError('Network request failed')).toBe(true)
  })

  it('classifies offline markers as network errors', () => {
    expect(isNetworkTtsError(NETWORK_TTS_ERROR_MESSAGE)).toBe(true)
    expect(isNetworkTtsError('No internet connection')).toBe(true)
    expect(isNetworkTtsError('You appear to be offline')).toBe(true)
  })

  it('does not classify content or service errors as network errors', () => {
    expect(isNetworkTtsError('This article has no readable text.')).toBe(false)
    expect(isNetworkTtsError('Speech service is busy. Try again in a moment.')).toBe(false)
    expect(isNetworkTtsError('TTS request failed: 503')).toBe(false)
    expect(isNetworkTtsError('Audio fetch failed: 404')).toBe(false)
    expect(isNetworkTtsError(null)).toBe(false)
    expect(isNetworkTtsError('')).toBe(false)
  })

  it('network errors are never transient (no skip path)', () => {
    for (const msg of ['Failed to fetch', NETWORK_TTS_ERROR_MESSAGE, 'Load failed']) {
      expect(isNetworkTtsError(msg)).toBe(true)
      // A network error must not ALSO be treated as a transient skip-after-1.5s error
      if (msg === NETWORK_TTS_ERROR_MESSAGE) {
        expect(isTransientTtsError(msg)).toBe(false)
      }
    }
  })
})

describe('isTransientTtsError', () => {
  it('treats busy / timeout / 5xx copy as transient', () => {
    expect(isTransientTtsError('Speech service is busy. Try again in a moment.')).toBe(true)
    expect(isTransientTtsError('TTS request timed out')).toBe(true)
    expect(isTransientTtsError('Speech generation failed. Try again.')).toBe(true)
    expect(isTransientTtsError('TTS request failed: 503')).toBe(true)
  })

  it('does not treat missing text as a service blip', () => {
    expect(isTransientTtsError('This article has no readable text.')).toBe(false)
    expect(isTransientTtsError(null)).toBe(false)
    expect(isTransientTtsError('')).toBe(false)
  })
})
