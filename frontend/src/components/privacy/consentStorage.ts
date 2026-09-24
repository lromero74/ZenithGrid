/**
 * Cookie-consent persistence: the remembered decision record.
 *
 * Stored in the visitor's own browser (local storage) — no consent tracking
 * is sent anywhere. Bump COOKIE_POLICY_VERSION whenever cookie usage or
 * policy text changes; decisions stored against an older version are ignored
 * so the visitor is asked again. Kept outside the context module so that
 * file only exports components (react-refresh).
 */

/**
 * Bump to re-prompt every visitor after a policy/usage change.
 * v2: YouTube video embeds joined TradingView in the functional category.
 */
export const COOKIE_POLICY_VERSION = 2
export const CONSENT_STORAGE_KEY = 'zenith-cookie-consent'

export interface CookieChoices {
  /** TradingView embeds and any future non-essential cookies. */
  functional: boolean
}

export interface ConsentRecord {
  version: number
  decidedAt: string
  choices: CookieChoices
}

function isValidRecord(value: unknown): value is ConsentRecord {
  if (!value || typeof value !== 'object') return false
  const record = value as Partial<ConsentRecord>
  return (
    record.version === COOKIE_POLICY_VERSION &&
    typeof record.decidedAt === 'string' &&
    !!record.choices &&
    typeof record.choices.functional === 'boolean'
  )
}

export function loadConsent(): ConsentRecord | null {
  try {
    const raw = localStorage.getItem(CONSENT_STORAGE_KEY)
    if (!raw) return null
    const parsed: unknown = JSON.parse(raw)
    return isValidRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function saveConsent(choices: CookieChoices): ConsentRecord {
  const record: ConsentRecord = {
    version: COOKIE_POLICY_VERSION,
    decidedAt: new Date().toISOString(),
    choices,
  }
  try {
    localStorage.setItem(CONSENT_STORAGE_KEY, JSON.stringify(record))
  } catch {
    /* storage unavailable — the in-memory decision still applies this visit */
  }
  return record
}
