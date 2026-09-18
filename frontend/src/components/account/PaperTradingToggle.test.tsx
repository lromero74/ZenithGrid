import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PaperTradingToggle } from './PaperTradingToggle'

const {
  mockIsLiveAccountAccessRestricted,
  mockNavigate,
  mockUseAccount,
  mockUseAuth,
} = vi.hoisted(() => ({
  mockIsLiveAccountAccessRestricted: vi.fn(),
  mockNavigate: vi.fn(),
  mockUseAccount: vi.fn(),
  mockUseAuth: vi.fn(),
}))

vi.mock('../../contexts/AccountContext', () => ({
  useAccount: () => mockUseAccount(),
}))

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => mockUseAuth(),
}))

vi.mock('react-router-dom', () => ({
  useNavigate: () => mockNavigate,
}))

vi.mock('./liveAccountAccess', () => ({
  isLiveAccountAccessRestricted: (user: unknown) => mockIsLiveAccountAccessRestricted(user),
}))

describe('PaperTradingToggle no-live-account guidance', () => {
  const user = { id: 7, is_superuser: false, groups: [] }

  beforeEach(() => {
    vi.resetAllMocks()
    vi.useFakeTimers()
    mockUseAuth.mockReturnValue({ user })
    mockUseAccount.mockReturnValue({
      accounts: [{
        id: 3,
        name: 'Paper',
        type: 'cex',
        is_paper_trading: true,
        is_default: true,
      }],
      selectedAccount: {
        id: 3,
        is_paper_trading: true,
      },
      selectAccount: vi.fn(),
    })
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  it('uses the shared restriction policy and shows restricted guidance', () => {
    mockIsLiveAccountAccessRestricted.mockReturnValue(true)

    render(<PaperTradingToggle />)

    expect(mockIsLiveAccountAccessRestricted).toHaveBeenCalledWith(user)
    const toggle = screen.getByRole('switch')
    expect(toggle).toHaveAttribute('title', 'Live exchange access is currently limited')

    fireEvent.click(toggle)

    expect(screen.getByText(
      'Live exchange access is currently limited. Paper trading remains available.'
    )).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /go to settings/i })).not.toBeInTheDocument()
  })

  it('shows eligible setup guidance and keeps the settings route available', () => {
    mockIsLiveAccountAccessRestricted.mockReturnValue(false)

    render(<PaperTradingToggle />)

    expect(mockIsLiveAccountAccessRestricted).toHaveBeenCalledWith(user)
    const toggle = screen.getByRole('switch')
    expect(toggle).toHaveAttribute(
      'title',
      'Add a live account in Settings to enable live trading'
    )

    fireEvent.click(toggle)

    expect(screen.getByText(
      'Add a live exchange account to enable live trading.'
    )).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /go to settings/i }))
    expect(mockNavigate).toHaveBeenCalledWith('/settings')
  })
})
