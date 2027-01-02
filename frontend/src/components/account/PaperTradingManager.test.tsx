import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

const { mockGetAccessToken } = vi.hoisted(() => ({
  mockGetAccessToken: vi.fn(() => 'test-token'),
}))

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ getAccessToken: mockGetAccessToken }),
}))

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => true,
}))

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(),
}))

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { authFetch } from '../../services/api'
import { PaperTradingManager } from './PaperTradingManager'

const queryClient = new QueryClient()
const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')

function renderManager() {
  return render(
    <QueryClientProvider client={queryClient}>
      <PaperTradingManager />
    </QueryClientProvider>,
  )
}

const balances = { USD: 100, USDC: 0 }

function okResponse(nextBalances = balances) {
  return {
    ok: true,
    json: async () => ({
      account_id: 7,
      account_name: 'Paper Trading',
      balances: nextBalances,
      is_paper_trading: true,
    }),
  }
}

describe('PaperTradingManager balance adjustments', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(authFetch).mockResolvedValue(okResponse() as Response)
  })

  it('sends a USDC deposit using the query parameters accepted by the API', async () => {
    const user = userEvent.setup()
    renderManager()

    await screen.findByRole('button', { name: 'Deposit' })
    await user.click(screen.getByRole('button', { name: 'Deposit' }))
    await user.selectOptions(screen.getByRole('combobox'), 'USDC')
    await user.type(screen.getByPlaceholderText('0.00'), '1000')
    await user.click(screen.getAllByRole('button', { name: 'Deposit' })[1])

    await screen.findByText('Deposited 1000 USDC successfully')
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['account-value-summary', 7] })
    expect(authFetch).toHaveBeenCalledWith('/api/paper-trading/deposit?currency=USDC&amount=1000', {
      method: 'POST',
      headers: { Authorization: 'Bearer test-token' },
    })
  })

  it('sends a withdrawal using the query parameters accepted by the API', async () => {
    const user = userEvent.setup()
    renderManager()

    await screen.findByRole('button', { name: 'Withdraw' })
    await user.click(screen.getByRole('button', { name: 'Withdraw' }))
    await user.selectOptions(screen.getByRole('combobox'), 'USDC')
    await user.type(screen.getByPlaceholderText('0.00'), '25')
    await user.click(screen.getAllByRole('button', { name: 'Withdraw' })[1])

    await screen.findByText('Withdrew 25 USDC successfully')
    expect(authFetch).toHaveBeenCalledWith('/api/paper-trading/withdraw?currency=USDC&amount=25', {
      method: 'POST',
      headers: { Authorization: 'Bearer test-token' },
    })
  })

  it('rejects a zero deposit before sending a balance adjustment', async () => {
    const user = userEvent.setup()
    renderManager()

    await screen.findByRole('button', { name: 'Deposit' })
    await user.click(screen.getByRole('button', { name: 'Deposit' }))
    await user.type(screen.getByPlaceholderText('0.00'), '0')
    await user.click(screen.getAllByRole('button', { name: 'Deposit' })[1])

    await screen.findByText('Please enter a valid positive amount')
    expect(authFetch).toHaveBeenCalledTimes(1)
  })

  it('shows the server error when a deposit request fails', async () => {
    vi.mocked(authFetch)
      .mockResolvedValueOnce(okResponse() as Response)
      .mockResolvedValueOnce({ ok: false } as Response)
    const user = userEvent.setup()
    renderManager()

    await screen.findByRole('button', { name: 'Deposit' })
    await user.click(screen.getByRole('button', { name: 'Deposit' }))
    await user.selectOptions(screen.getByRole('combobox'), 'USDC')
    await user.type(screen.getByPlaceholderText('0.00'), '1000')
    await user.click(screen.getAllByRole('button', { name: 'Deposit' })[1])

    await screen.findByText('Deposit failed')
    expect(authFetch).toHaveBeenLastCalledWith('/api/paper-trading/deposit?currency=USDC&amount=1000', {
      method: 'POST',
      headers: { Authorization: 'Bearer test-token' },
    })
  })
})
