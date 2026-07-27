import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, test, vi } from 'vitest'

import { BotBudgetRebalancer } from './BotBudgetRebalancer'
import { getRebalancerState, saveRebalancerGroup } from '../../services/botRebalancerApi'

const { mockAddToast } = vi.hoisted(() => ({
  mockAddToast: vi.fn(),
}))

vi.mock('../../services/botRebalancerApi', () => ({
  getRebalancerState: vi.fn(),
  saveRebalancerGroup: vi.fn(),
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

const mockGetRebalancerState = vi.mocked(getRebalancerState)
const mockSaveRebalancerGroup = vi.mocked(saveRebalancerGroup)

function group(baseCurrency: string, botId?: number, botName?: string) {
  return [{
    base_currency: baseCurrency,
    max_total_pct: 100,
    overweight_tolerance_pct: 5,
    enabled: true,
    bots: botId === undefined ? [] : [{
      id: botId,
      name: botName ?? `Bot ${botId}`,
      is_active: false,
      budget_percentage: 0,
      bot_rebalancer_enabled: false,
      bot_rebalancer_target_pct: 0,
      rebalancer_bot_overweight: false,
      quote_currency: baseCurrency,
      open_positions_count: 0,
    }],
  }]
}

describe('BotBudgetRebalancer quote revisions', () => {
  beforeEach(() => {
    vi.resetAllMocks()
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

  test('ignores an older response that finishes after a base change', async () => {
    let resolveOld: (value: ReturnType<typeof group>) => void = () => undefined
    let resolveCurrent: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveOld = resolve
      }))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveCurrent = resolve
      }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD:BTC-USD" />
    )
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledTimes(1))

    rerender(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USDC:BTC-USDC" />
    )
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledTimes(2))

    await act(async () => {
      resolveCurrent(group('USDC'))
    })
    expect(await screen.findByText('USDC Bots')).toBeInTheDocument()

    await act(async () => {
      resolveOld(group('USD'))
    })

    expect(screen.getByText('USDC Bots')).toBeInTheDocument()
    expect(screen.queryByText('USD Bots')).not.toBeInTheDocument()
  })

  test('does not show a delayed response from the previously selected account', async () => {
    let resolvePreviousAccount: (value: ReturnType<typeof group>) => void = () => undefined
    let resolveCurrentAccount: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolvePreviousAccount = resolve
      }))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveCurrentAccount = resolve
      }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD" />
    )
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledWith(1))

    rerender(<BotBudgetRebalancer accountId={2} botsRevision="81:USDC" />)
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledWith(2))

    await act(async () => {
      resolveCurrentAccount(group('USDC'))
    })
    expect(await screen.findByText('USDC Bots')).toBeInTheDocument()

    await act(async () => {
      resolvePreviousAccount(group('USD'))
    })

    expect(screen.getByText('USDC Bots')).toBeInTheDocument()
    expect(screen.queryByText('USD Bots')).not.toBeInTheDocument()
  })

  test('keeps the current load pending when an older account request rejects', async () => {
    let rejectPreviousAccount: (reason?: unknown) => void = () => undefined
    let resolveCurrentAccount: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockImplementationOnce(() => new Promise((_resolve, reject) => {
        rejectPreviousAccount = reject
      }))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveCurrentAccount = resolve
      }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD" />
    )
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledWith(1))

    rerender(<BotBudgetRebalancer accountId={2} botsRevision="81:USDC" />)
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledWith(2))

    await act(async () => {
      rejectPreviousAccount(new Error('old account failed'))
    })

    expect(screen.getByText('Loading Bot Budget Rebalancer…')).toBeInTheDocument()
    expect(screen.queryByText('Failed to load rebalancer state.')).not.toBeInTheDocument()

    await act(async () => {
      resolveCurrentAccount(group('USDC'))
    })
    expect(await screen.findByText('USDC Bots')).toBeInTheDocument()
  })

  test('ignores a save that completes after switching accounts', async () => {
    let resolvePreviousSave: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockResolvedValueOnce(group('USD', 39, 'Account One Bot'))
      .mockResolvedValueOnce(group('USD', 81, 'Account Two Bot'))
      .mockResolvedValueOnce(group('USD', 39, 'Account One Bot'))
    mockSaveRebalancerGroup.mockImplementationOnce(() => new Promise((resolve) => {
      resolvePreviousSave = resolve
    }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD" />
    )
    expect(await screen.findByText('USD Bots')).toBeInTheDocument()
    fireEvent.click(screen.getByText('USD Bots'))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USD Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))

    rerender(<BotBudgetRebalancer accountId={2} botsRevision="81:USD" />)
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledWith(2))
    fireEvent.click(await screen.findByText('USD Bots'))
    expect(await screen.findByText('Account Two Bot')).toBeInTheDocument()

    await act(async () => {
      resolvePreviousSave([])
    })

    expect(mockGetRebalancerState).toHaveBeenCalledTimes(2)
    expect(mockAddToast).not.toHaveBeenCalledWith(expect.objectContaining({
      title: 'Rebalancer Saved',
    }))
    expect(screen.getByText('Account Two Bot')).toBeInTheDocument()
    expect(screen.queryByText('Account One Bot')).not.toBeInTheDocument()
  })

  test('ignores a save that completes after the bot base changes', async () => {
    let resolveUsdSave: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockResolvedValueOnce(group('USD', 39, 'USD Bot'))
      .mockResolvedValueOnce(group('USDC', 39, 'USDC Bot'))
      .mockResolvedValueOnce(group('USD', 39, 'USD Bot'))
    mockSaveRebalancerGroup.mockImplementationOnce(() => new Promise((resolve) => {
      resolveUsdSave = resolve
    }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD:BTC-USD" />
    )
    expect(await screen.findByText('USD Bots')).toBeInTheDocument()
    fireEvent.click(screen.getByText('USD Bots'))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USD Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))

    rerender(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USDC:BTC-USDC" />
    )
    expect(await screen.findByText('USDC Bots')).toBeInTheDocument()

    await act(async () => {
      resolveUsdSave([])
    })

    expect(mockGetRebalancerState).toHaveBeenCalledTimes(2)
    expect(mockAddToast).not.toHaveBeenCalledWith(expect.objectContaining({
      title: 'Rebalancer Saved',
    }))
    expect(screen.getByText('USDC Bots')).toBeInTheDocument()
    expect(screen.queryByText('USD Bots')).not.toBeInTheDocument()
  })

  test('stale rejected save cannot clear a current save or show an error', async () => {
    let rejectUsdSave: (reason?: unknown) => void = () => undefined
    let resolveUsdcSave: (value: ReturnType<typeof group>) => void = () => undefined
    mockGetRebalancerState
      .mockResolvedValueOnce(group('USD', 39, 'USD Bot'))
      .mockResolvedValueOnce(group('USDC', 39, 'USDC Bot'))
      .mockResolvedValueOnce(group('USDC', 39, 'USDC Bot'))
    mockSaveRebalancerGroup
      .mockImplementationOnce(() => new Promise((_resolve, reject) => {
        rejectUsdSave = reject
      }))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveUsdcSave = resolve
      }))

    const { rerender } = render(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USD:BTC-USD" />
    )
    fireEvent.click(await screen.findByText('USD Bots'))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USD Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))

    rerender(
      <BotBudgetRebalancer accountId={1} botsRevision="39:USDC:BTC-USDC" />
    )
    fireEvent.click(await screen.findByText('USDC Bots'))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(2))

    await act(async () => {
      rejectUsdSave(new Error('old USD save failed'))
    })

    expect(screen.getByRole('button', { name: 'Saving…' })).toBeDisabled()
    expect(mockAddToast).not.toHaveBeenCalledWith(expect.objectContaining({
      title: 'Save Failed',
    }))
    expect(mockGetRebalancerState).toHaveBeenCalledTimes(2)

    await act(async () => {
      resolveUsdcSave([])
    })
    await waitFor(() => expect(mockGetRebalancerState).toHaveBeenCalledTimes(3))
  })
})
