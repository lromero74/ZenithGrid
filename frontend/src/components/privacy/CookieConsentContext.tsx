/**
 * Cookie-consent context object + accessor hook (no components — the Provider
 * lives in CookieConsentProvider.tsx, mirroring contexts/*Provider splits).
 */
import { createContext, useContext } from 'react'
import type { CookieChoices } from './consentStorage'

export type ConsentStatus = 'unknown' | 'decided'

export interface CookieConsentContextValue {
  status: ConsentStatus
  choices: CookieChoices
  decidedAt: string | null
  /** Persisted grant OR a session-only allow. Gates all non-essential loads. */
  canUseFunctional: boolean
  acceptAll: () => void
  rejectNonEssential: () => void
  saveChoices: (choices: CookieChoices) => void
  /** Unblock functional embeds for this tab only — not remembered. */
  allowFunctionalOnce: () => void
  /** Revoke the remembered functional grant (stays revoked until re-allowed). */
  withdrawFunctional: () => void
  preferencesOpen: boolean
  setPreferencesOpen: (open: boolean) => void
}

export const CookieConsentContext = createContext<CookieConsentContextValue | null>(null)

export function useCookieConsent(): CookieConsentContextValue {
  const ctx = useContext(CookieConsentContext)
  if (!ctx) throw new Error('useCookieConsent must be used inside CookieConsentProvider')
  return ctx
}
