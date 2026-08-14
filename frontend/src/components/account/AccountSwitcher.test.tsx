import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AccountSwitcher } from './AccountSwitcher'

const cexAccount = {
  id: 1,
  name: 'Coinbase Main',
  type: 'cex' as const,
  is_default: true,
  is_active: true,
  is_paper_trading: false,
  exchange: 'coinbase',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  bot_count: 1,
}

vi.mock('../../contexts/AccountContext', () => ({
  useAccount: () => ({
    accounts: [cexAccount],
    selectedAccount: cexAccount,
    selectAccount: vi.fn(),
    isLoading: false,
    pendingInvitationCount: 0,
    isOwner: () => true,
    getOwnedAccounts: () => [cexAccount],
    getSharedAccounts: () => [],
  }),
  getChainName: () => 'Ethereum',
}))

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { is_superuser: false } }),
}))

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => true,
}))

describe('AccountSwitcher', () => {
  test('keeps the account menu inside a phone viewport', async () => {
    const user = userEvent.setup()
    render(<AccountSwitcher />)

    await user.click(screen.getByRole('button', { name: /coinbase main/i }))
    const panel = screen.getByText('Your Accounts').closest('[class*="absolute"]')
    expect(panel?.className).toContain('min(20rem')
  })
})
