/**
 * Tests for the cookie-consent banner and preferences modal.
 */
import { describe, test, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { COOKIE_POLICY_VERSION, loadConsent } from './consentStorage'
import { CookieConsentProvider } from './CookieConsentProvider'
import { CookieConsentBanner } from './CookieConsentBanner'

function renderBanner() {
  return render(
    <CookieConsentProvider>
      <CookieConsentBanner />
    </CookieConsentProvider>
  )
}

beforeEach(() => {
  localStorage.clear()
})

describe('CookieConsentBanner', () => {
  test('shows accept, reject, and customize actions while undecided', async () => {
    renderBanner()
    expect(await screen.findByRole('button', { name: /accept all/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /reject non-essential/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /customize/i })).toBeTruthy()
  })

  test('names both optional embeds that set cookies', async () => {
    renderBanner()
    const region = await screen.findByRole('region', { name: /cookie consent/i })
    expect(region.textContent).toMatch(/TradingView/)
    expect(region.textContent).toMatch(/YouTube/)
  })

  test('accept-all hides the banner and remembers functional consent', async () => {
    const user = userEvent.setup()
    renderBanner()
    await user.click(await screen.findByRole('button', { name: /accept all/i }))

    expect(screen.queryByRole('button', { name: /accept all/i })).toBeNull()
    expect(loadConsent()?.choices.functional).toBe(true)
  })

  test('reject hides the banner and remembers the rejection', async () => {
    const user = userEvent.setup()
    renderBanner()
    await user.click(await screen.findByRole('button', { name: /reject non-essential/i }))

    expect(screen.queryByRole('button', { name: /reject non-essential/i })).toBeNull()
    expect(loadConsent()?.choices.functional).toBe(false)
  })

  test('stays hidden when a decision is already remembered', () => {
    localStorage.setItem(
      'zenith-cookie-consent',
      JSON.stringify({ version: COOKIE_POLICY_VERSION, decidedAt: new Date().toISOString(), choices: { functional: false } })
    )
    renderBanner()
    expect(screen.queryByRole('button', { name: /accept all/i })).toBeNull()
  })

  test('customize opens preferences where functional can be enabled and saved', async () => {
    const user = userEvent.setup()
    renderBanner()
    await user.click(await screen.findByRole('button', { name: /customize/i }))

    const functionalToggle = await screen.findByRole('switch', { name: /functional/i })
    expect(functionalToggle.getAttribute('aria-checked')).toBe('false')
    await user.click(functionalToggle)
    await user.click(screen.getByRole('button', { name: /save choices/i }))

    expect(loadConsent()?.choices.functional).toBe(true)
    expect(screen.queryByRole('button', { name: /accept all/i })).toBeNull()
  })

  test('necessary cookies are shown as always-on with no opt-out', async () => {
    const user = userEvent.setup()
    renderBanner()
    await user.click(await screen.findByRole('button', { name: /customize/i }))

    const necessaryToggle = await screen.findByRole('switch', { name: /strictly necessary/i })
    expect(necessaryToggle.getAttribute('aria-checked')).toBe('true')
    expect(necessaryToggle.hasAttribute('disabled')).toBe(true)
    // The required disclosures name the edge-security cookies.
    expect(screen.getByText('__cf_bm')).toBeTruthy()
  })
})
