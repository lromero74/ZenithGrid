import { act, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, test, vi } from 'vitest'

import { BotBudgetRebalancer } from './BotBudgetRebalancer'
import { getRebalancerState } from '../../services/botRebalancerApi'

vi.mock('../../services/botRebalancerApi', () => ({
  getRebalancerState: vi.fn(),
  saveRebalancerGroup: vi.fn(),
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: vi.fn() }),
}))

const mockGetRebalancerState = vi.mocked(getRebalancerState)

function group(baseCurrency: string) {
  return [{
    base_currency: baseCurrency,
    max_total_pct: 100,
    overweight_tolerance_pct: 5,
    enabled: true,
    bots: [],
  }]
}

describe('BotBudgetRebalancer quote revisions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  test('reloads currency groups when the bot quote revision changes', async () => {
    mockGetRebalancerState
      .mockResolvedValueOnce(group('USD'))
      .mockResolvedValueOnce(group('USDC'))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD" />
    )
    expect(await screen.findByText('USD Bots')).toBeInTheDocument()

    await act(async () => {
      rerender(<BotBudgetRebalancer accountId={1} botsRevision="39:USDC" />)
    })

    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledTimes(2))
    expect(await screen.findByText('USDC Bots')).toBeInTheDocument()
  })

  test('does not reload groups when an unrelated bot field changes', async () => {
    mockGetRebalancerState.mockResolvedValue(group('USD'))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD" />
    )
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledTimes(1))

    rerender(<BotBudgetRebalancer accountId={1} botsRevision="39:USD" />)

    expect(mockGetRebalancerState).toHaveBeenCalledTimes(1)
  })
})
