import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { PendingInvitationsPopover } from './PendingInvitationsPopover'

vi.mock('../../contexts/AccountContext', () => ({
  useAccount: () => ({
    pendingInvitations: [{
      token: 'inv-1',
      account_name: 'Shared Coinbase',
      invited_by: 'Ada',
      role: 'viewer',
      expires_at: '2026-09-01T00:00:00Z',
    }],
    pendingInvitationCount: 1,
    declineInvitation: vi.fn(),
    refreshInvitations: vi.fn(),
  }),
}))

describe('PendingInvitationsPopover', () => {
  test('names the bell and close control and keeps the menu on a phone', async () => {
    const user = userEvent.setup()
    render(<PendingInvitationsPopover />)

    const bell = screen.getByRole('button', { name: 'Account invitations' })
    expect(bell).toHaveAttribute('aria-label', 'Account invitations')
    expect(bell.className).toContain('min-h-11')

    await user.click(bell)
    const close = screen.getByRole('button', { name: 'Close invitations' })
    expect(close.className).toMatch(/min-h-11/)
    const panel = screen.getByText('Account Invitations').closest('[class*="absolute"]')
    expect(panel?.className).toContain('min(20rem')
  })
})
