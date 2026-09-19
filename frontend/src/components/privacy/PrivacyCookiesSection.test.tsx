/**
 * Tests for the Settings privacy section: status display, preferences
 * re-entry, and warned revocation of functional consent.
 */
import { describe, test, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CookieConsentProvider } from './CookieConsentProvider'
import { CookieConsentBanner } from './CookieConsentBanner'
import { PrivacyCookiesSection } from './PrivacyCookiesSection'

const confirmMock = vi.fn()
const toastMock = vi.fn()

vi.mock('../../contexts/ConfirmContext', () => ({
  useConfirm: () => confirmMock,
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: toastMock }),
}))

function renderSection() {
  // The banner owns the preferences modal; the section only opens it.
  return render(
    <CookieConsentProvider>
      <PrivacyCookiesSection />
      <CookieConsentBanner />
    </CookieConsentProvider>
  )
}

function storeDecision(functional: boolean) {
  localStorage.setItem(
    'zenith-cookie-consent',
    JSON.stringify({ version: 1, decidedAt: '2026-09-19T12:00:00.000Z', choices: { functional } })
  )
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  confirmMock.mockResolvedValue(true)
})

describe('PrivacyCookiesSection', () => {
  test('reports undecided state with no withdraw action', () => {
    renderSection()
    expect(screen.getByText(/not decided yet/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /withdraw/i })).toBeNull()
  })

  test('reports an allowed grant and offers withdrawal', () => {
    storeDecision(true)
    renderSection()
    expect(screen.getByText(/allowed/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /withdraw functional consent/i })).toBeTruthy()
  })

  test('withdraw asks for confirmation, revokes, and warns what breaks', async () => {
    const user = userEvent.setup()
    storeDecision(true)
    renderSection()

    await user.click(screen.getByRole('button', { name: /withdraw functional consent/i }))

    expect(confirmMock).toHaveBeenCalledOnce()
    const options = confirmMock.mock.calls[0][0]
    expect(options.message).toMatch(/TradingView/i)
    expect(screen.getByText(/rejected|not allowed/i)).toBeTruthy()
    expect(toastMock).toHaveBeenCalledOnce()
  })

  test('cancelled confirmation leaves the grant intact', async () => {
    const user = userEvent.setup()
    confirmMock.mockResolvedValue(false)
    storeDecision(true)
    renderSection()

    await user.click(screen.getByRole('button', { name: /withdraw functional consent/i }))

    expect(screen.getByText(/allowed/i)).toBeTruthy()
    expect(toastMock).not.toHaveBeenCalled()
  })

  test('preferences button re-opens the cookie settings', async () => {
    const user = userEvent.setup()
    storeDecision(false)
    renderSection()

    await user.click(screen.getByRole('button', { name: /cookie preferences/i }))
    expect(await screen.findByRole('dialog', { name: /cookie preferences/i })).toBeTruthy()
  })
})
