/**
 * Tests for cookie-consent state: persistence, policy-version re-prompt,
 * accept/reject/customize, session-only allow, and revocation.
 */
import { describe, test, expect, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import {
  COOKIE_POLICY_VERSION,
  CONSENT_STORAGE_KEY,
  loadConsent,
  saveConsent,
} from './consentStorage'
import { CookieConsentProvider } from './CookieConsentProvider'
import { useCookieConsent } from './CookieConsentContext'

function renderConsentHook() {
  return renderHook(() => useCookieConsent(), {
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <CookieConsentProvider>{children}</CookieConsentProvider>
    ),
  })
}

beforeEach(() => {
  localStorage.clear()
})

describe('loadConsent', () => {
  test('returns null when nothing is stored', () => {
    expect(loadConsent()).toBeNull()
  })

  test('returns null for corrupt JSON', () => {
    localStorage.setItem(CONSENT_STORAGE_KEY, 'not-json{')
    expect(loadConsent()).toBeNull()
  })

  test('returns null when the stored policy version is stale (re-prompt)', () => {
    localStorage.setItem(
      CONSENT_STORAGE_KEY,
      JSON.stringify({
        version: COOKIE_POLICY_VERSION - 1,
        decidedAt: new Date().toISOString(),
        choices: { functional: true },
      })
    )
    expect(loadConsent()).toBeNull()
  })

  test('re-prompts visitors whose grant predates the YouTube disclosure (policy v1)', () => {
    localStorage.setItem(
      CONSENT_STORAGE_KEY,
      JSON.stringify({ version: 1, decidedAt: new Date().toISOString(), choices: { functional: true } })
    )
    expect(loadConsent()).toBeNull()
  })

  test('returns the record when version matches', () => {
    const saved = saveConsent({ functional: false })
    expect(loadConsent()).toEqual(saved)
  })
})

describe('useCookieConsent decisions', () => {
  test('starts undecided with functional embeds blocked', () => {
    const { result } = renderConsentHook()
    expect(result.current.status).toBe('unknown')
    expect(result.current.canUseFunctional).toBe(false)
  })

  test('acceptAll enables functional and persists the decision', () => {
    const { result } = renderConsentHook()
    act(() => { result.current.acceptAll() })

    expect(result.current.status).toBe('decided')
    expect(result.current.choices.functional).toBe(true)
    expect(result.current.canUseFunctional).toBe(true)
    const stored = loadConsent()
    expect(stored?.choices.functional).toBe(true)
    expect(stored?.version).toBe(COOKIE_POLICY_VERSION)
    expect(typeof stored?.decidedAt).toBe('string')
  })

  test('rejectNonEssential keeps functional blocked and persists', () => {
    const { result } = renderConsentHook()
    act(() => { result.current.rejectNonEssential() })

    expect(result.current.status).toBe('decided')
    expect(result.current.canUseFunctional).toBe(false)
    expect(loadConsent()?.choices.functional).toBe(false)
  })

  test('restores a persisted decision instead of re-prompting', () => {
    saveConsent({ functional: true })
    const { result } = renderConsentHook()
    expect(result.current.status).toBe('decided')
    expect(result.current.canUseFunctional).toBe(true)
  })

  test('allowFunctionalOnce unblocks embeds for the session without persisting', () => {
    const { result } = renderConsentHook()
    act(() => { result.current.allowFunctionalOnce() })

    expect(result.current.canUseFunctional).toBe(true)
    expect(result.current.status).toBe('unknown')
    expect(loadConsent()).toBeNull()
  })

  test('withdrawFunctional revokes the persisted grant but keeps the record', () => {
    saveConsent({ functional: true })
    const { result } = renderConsentHook()
    expect(result.current.canUseFunctional).toBe(true)

    act(() => { result.current.withdrawFunctional() })

    expect(result.current.status).toBe('decided')
    expect(result.current.choices.functional).toBe(false)
    expect(result.current.canUseFunctional).toBe(false)
    expect(loadConsent()?.choices.functional).toBe(false)
  })
})
