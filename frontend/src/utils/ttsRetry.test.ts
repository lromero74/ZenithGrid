import { describe, expect, it } from 'vitest'
import {
  isRetryableTtsStatus,
  isTransientTtsError,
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
