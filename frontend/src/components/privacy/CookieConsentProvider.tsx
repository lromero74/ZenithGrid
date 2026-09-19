/**
 * Cookie-consent Provider component (context + hook live in
 * CookieConsentContext.tsx).
 */
import { useCallback, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { loadConsent, saveConsent } from './consentStorage'
import type { CookieChoices } from './consentStorage'
import { CookieConsentContext } from './CookieConsentContext'
import type { CookieConsentContextValue } from './CookieConsentContext'

export function CookieConsentProvider({ children }: { children: ReactNode }) {
  const [record, setRecord] = useState(() => loadConsent())
  const [sessionAllowFunctional, setSessionAllowFunctional] = useState(false)
  const [preferencesOpen, setPreferencesOpen] = useState(false)

  const decide = useCallback((choices: CookieChoices) => {
    setRecord(saveConsent(choices))
    setSessionAllowFunctional(false)
    setPreferencesOpen(false)
  }, [])

  const value = useMemo<CookieConsentContextValue>(() => ({
    status: record ? 'decided' : 'unknown',
    choices: record?.choices ?? { functional: false },
    decidedAt: record?.decidedAt ?? null,
    canUseFunctional: (record?.choices.functional ?? false) || sessionAllowFunctional,
    acceptAll: () => decide({ functional: true }),
    rejectNonEssential: () => decide({ functional: false }),
    saveChoices: (choices: CookieChoices) => decide(choices),
    allowFunctionalOnce: () => setSessionAllowFunctional(true),
    withdrawFunctional: () => {
      setSessionAllowFunctional(false)
      setRecord(saveConsent({ functional: false }))
    },
    preferencesOpen,
    setPreferencesOpen,
  }), [record, sessionAllowFunctional, preferencesOpen, decide])

  return (
    <CookieConsentContext.Provider value={value}>
      {children}
    </CookieConsentContext.Provider>
  )
}
