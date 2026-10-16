import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, test, vi } from 'vitest'

import { BotBudgetRebalancer } from './BotBudgetRebalancer'
import { getRebalancerState, saveRebalancerGroup } from '../../services/botRebalancerApi'

const { mockAddToast, mockConfirm } = vi.hoisted(() => ({
  mockAddToast: vi.fn(),
  mockConfirm: vi.fn(),
}))

vi.mock('../../services/botRebalancerApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/botRebalancerApi')>()
  return {
    ...actual,
    getRebalancerState: vi.fn(),
    saveRebalancerGroup: vi.fn(),
  }
})

vi.mock('../../contexts/ConfirmContext', () => ({
  useConfirm: () => mockConfirm,
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: mockAddToast }),
}))

const permState = vi.hoisted(() => ({ canWrite: true }))

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => permState.canWrite,
}))

const mockGetRebalancerState = vi.mocked(getRebalancerState)
const mockSaveRebalancerGroup = vi.mocked(saveRebalancerGroup)

function group(baseCurrency: string, botId?: number, botName?: string) {
  return [{
    base_currency: baseCurrency,
    max_total_pct: 100,
    overweight_tolerance_pct: 5,
    enabled: true,
    adaptive_enabled: false,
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

describe('ceiling-change redistribute prompt', () => {
  beforeEach(() => {
    vi.resetAllMocks()
  })

  const fourBots = (target: number) => [{
    base_currency: 'USDC',
    max_total_pct: 160,
    overweight_tolerance_pct: 5,
    enabled: true,
    bots: [1, 2, 3, 4].map((id) => ({
      id, name: `Bot ${id}`, is_active: false,
      budget_percentage: target,
      bot_rebalancer_enabled: true,
      bot_rebalancer_target_pct: target,
      rebalancer_bot_overweight: false,
      quote_currency: 'USDC',
      open_positions_count: 0,
    })),
  }]

  test('raising the ceiling offers redistribution and applies it on confirm', async () => {
    mockGetRebalancerState.mockResolvedValue(fourBots(40))
    mockConfirm.mockResolvedValue(true)
    mockSaveRebalancerGroup.mockResolvedValue([])

    render(<BotBudgetRebalancer accountId={1} botsRevision="39:USDC" />)
    fireEvent.click(await screen.findByText('USDC Bots'))

    const maxInput = await screen.findByDisplayValue('160') as HTMLInputElement
    fireEvent.change(maxInput, { target: { value: '180' } })
    fireEvent.blur(maxInput)

    await waitFor(() => expect(mockConfirm).toHaveBeenCalledTimes(1))
    expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Redistribute sliders?',
    }))

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    const payload = mockSaveRebalancerGroup.mock.calls[0][0]
    expect(payload.max_total_pct).toBe(180)
    expect(payload.bots.map((b: { target_pct: number }) => b.target_pct)).toEqual([45, 45, 45, 45])
  })

  test('declining keeps existing sliders', async () => {
    mockGetRebalancerState.mockResolvedValue(fourBots(40))
    mockConfirm.mockResolvedValue(false)
    mockSaveRebalancerGroup.mockResolvedValue([])

    render(<BotBudgetRebalancer accountId={1} botsRevision="39:USDC" />)
    fireEvent.click(await screen.findByText('USDC Bots'))

    const maxInput = await screen.findByDisplayValue('160') as HTMLInputElement
    fireEvent.change(maxInput, { target: { value: '180' } })
    fireEvent.blur(maxInput)

    await waitFor(() => expect(mockConfirm).toHaveBeenCalledTimes(1))

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    const payload = mockSaveRebalancerGroup.mock.calls[0][0]
    expect(payload.bots.map((b: { target_pct: number }) => b.target_pct)).toEqual([40, 40, 40, 40])
  })
})

describe('proportionalFill', () => {
  const slot = (bot_id: number, target_pct: number, extra = {}) => ({
    bot_id, enabled: true, target_pct, locked: false, bound: false, ...extra,
  })

  test('scales up evenly to the new ceiling', async () => {
    const { proportionalFill } = await import('./rebalancerMath')
    const out = proportionalFill([slot(1, 40), slot(2, 40), slot(3, 40), slot(4, 40)], 180)
    expect(out.map((s) => s.target_pct)).toEqual([45, 45, 45, 45])
  })

  test('scales down to a lowered ceiling', async () => {
    const { proportionalFill } = await import('./rebalancerMath')
    const out = proportionalFill([slot(1, 50), slot(2, 50)], 80)
    expect(out.map((s) => s.target_pct)).toEqual([40, 40])
  })

  test('preserves ratios and skips locked bots', async () => {
    const { proportionalFill } = await import('./rebalancerMath')
    const out = proportionalFill(
      [slot(1, 40, { locked: true }), slot(2, 20), slot(3, 60)], 180)
    expect(out[0].target_pct).toBe(40)
    // Remaining 140 shared 20:60 → 35 + 105
    expect(out[1].target_pct).toBe(35)
    expect(out[2].target_pct).toBe(105)
  })

  test('all-zero slots split evenly', async () => {
    const { proportionalFill } = await import('./rebalancerMath')
    const out = proportionalFill([slot(1, 0), slot(2, 0)], 100)
    expect(out.map((s) => s.target_pct)).toEqual([50, 50])
  })

  test('nothing adjustable returns slots unchanged', async () => {
    const { proportionalFill } = await import('./rebalancerMath')
    const slots = [slot(1, 40, { locked: true }), slot(2, 40, { enabled: false })]
    expect(proportionalFill(slots, 180)).toBe(slots)
  })
})

describe('BotBudgetRebalancer adaptive display', () => {
  beforeEach(() => {
    vi.resetAllMocks()
  })

  function adaptiveGroup(adaptive: boolean, busyLive: number, idleLive: number, intensity?: string) {
    return [{
      base_currency: 'USDC',
      max_total_pct: 200,
      overweight_tolerance_pct: 5,
      enabled: true,
      adaptive_enabled: adaptive,
      ...(intensity !== undefined ? { adaptive_intensity: intensity } : {}),
      bots: [
        {
          id: 1,
          name: 'Busy Bot',
          is_active: true,
          budget_percentage: busyLive,
          bot_rebalancer_enabled: true,
          bot_rebalancer_target_pct: 50,
          rebalancer_bot_overweight: false,
          quote_currency: 'USDC',
          open_positions_count: 9,
        },
        {
          id: 2,
          name: 'Idle Bot',
          is_active: true,
          budget_percentage: idleLive,
          bot_rebalancer_enabled: true,
          bot_rebalancer_target_pct: 50,
          rebalancer_bot_overweight: false,
          quote_currency: 'USDC',
          open_positions_count: 0,
        },
      ],
    }]
  }

  async function expandUsdc() {
    fireEvent.click(await screen.findByText('USDC Bots'))
    expect(await screen.findByText('Busy Bot')).toBeInTheDocument()
  }

  test('shows boost and lent pills with live-vs-target when adaptive is live', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(true, 55, 45))
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.getByText('+5.0')).toBeInTheDocument()
    expect(screen.getByText('−5.0')).toBeInTheDocument()
    expect(screen.getByText('55.0%')).toBeInTheDocument()
    expect(screen.getAllByText('tgt 50.0').length).toBe(2)
    expect(screen.getByText('Adaptive • live')).toBeInTheDocument()
  })

  test('hides live display when adaptive is off even with drift', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(false, 55, 45))
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.queryByText('+5.0')).not.toBeInTheDocument()
    expect(screen.queryByText('−5.0')).not.toBeInTheDocument()
    expect(screen.queryByText('Adaptive • live')).not.toBeInTheDocument()
    // Targets still shown.
    expect(screen.getAllByText('50.0%').length).toBeGreaterThan(0)
  })

  test('shows no pills when live equals target', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(true, 50, 50))
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.queryByText('+5.0')).not.toBeInTheDocument()
    expect(screen.getByText('Adaptive')).toBeInTheDocument()
    expect(screen.queryByText('Adaptive • live')).not.toBeInTheDocument()
  })

  test('toggling adaptive persists through save', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(false, 50, 50))
    mockSaveRebalancerGroup.mockResolvedValue([])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    fireEvent.click(screen.getByRole('switch', { name: 'Adaptive allocation for USDC group' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))

    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    expect(mockSaveRebalancerGroup).toHaveBeenCalledWith(
      expect.objectContaining({ adaptive_enabled: true })
    )
  })

  test('shows stored lend strength selected', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(true, 50, 50, 'heavy'))
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.getByRole('button', { name: 'Heavy' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Light' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: 'Medium' })).toHaveAttribute('aria-pressed', 'false')
  })

  test('falls back to Medium when intensity is missing', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(true, 50, 50))
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.getByRole('button', { name: 'Medium' })).toHaveAttribute('aria-pressed', 'true')
  })

  test('changing strength persists through save', async () => {
    mockGetRebalancerState.mockResolvedValue(adaptiveGroup(true, 50, 50))
    mockSaveRebalancerGroup.mockResolvedValue([])
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    fireEvent.click(screen.getByRole('button', { name: 'Heavy' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))

    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    expect(mockSaveRebalancerGroup).toHaveBeenCalledWith(
      expect.objectContaining({ adaptive_intensity: 'heavy' })
    )
  })
})

describe('BotBudgetRebalancer soft-block redistribution mirror', () => {
  const HOVER_COPY =
    'Blocked pairs sit out, so the rest run a little hotter while blocks are active. ' +
    'Turn soft-block off (or let coins earn their way out) to restore prior sizes.'

  function redistributedGroup() {
    const bot = (id: number, target: number, effective: number | null, softBlocked: boolean) => ({
      id,
      name: `Bot ${id}`,
      is_active: true,
      budget_percentage: target,
      bot_rebalancer_enabled: true,
      bot_rebalancer_target_pct: target,
      rebalancer_bot_overweight: false,
      quote_currency: 'USD',
      open_positions_count: 0,
      soft_blocked: softBlocked,
      effective_pct: effective,
    })
    return [{
      base_currency: 'USD',
      max_total_pct: 100,
      overweight_tolerance_pct: 5,
      enabled: true,
      adaptive_enabled: false,
      bots: [
        bot(1, 20, 0, true),
        bot(2, 30, 37.5, false),
        bot(3, 50, 62.5, false),
      ],
    }]
  }

  beforeEach(() => {
    vi.resetAllMocks()
  })

  test('mirrors server effective sizes with the exact hover copy', async () => {
    mockGetRebalancerState.mockResolvedValue(redistributedGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    fireEvent.click(await screen.findByText('USD Bots'))
    expect(await screen.findByText('runs 0.0')).toHaveAttribute('title', HOVER_COPY)
    expect(screen.getByText('runs 37.5')).toHaveAttribute('title', HOVER_COPY)
    expect(screen.getByText('runs 62.5')).toHaveAttribute('title', HOVER_COPY)
  })

  test('shows nothing extra when the backend sends no effective weights', async () => {
    mockGetRebalancerState.mockResolvedValue(group('USD', 1, 'Bot 1'))
    render(<BotBudgetRebalancer accountId={1} />)
    fireEvent.click(await screen.findByText('USD Bots'))
    await screen.findByText('Bot 1')
    expect(screen.queryByText(/runs /)).not.toBeInTheDocument()
  })
})

describe('BotBudgetRebalancer read-only (no bots:write, e.g. demo users)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    permState.canWrite = false
  })

  test('adaptive switch and save are disabled and nothing is saved', async () => {
    mockGetRebalancerState.mockResolvedValue(group('USD', 1))
    render(<BotBudgetRebalancer accountId={1} />)
    const header = await screen.findByText('USD Bots')
    fireEvent.click(header)
    const toggle = await screen.findByRole('switch', { name: /Adaptive allocation for USD group/ })
    expect(toggle).toBeDisabled()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByRole('button', { name: /Save USD Group/ })).toBeDisabled()
    expect(screen.getByText(/View only/)).toBeInTheDocument()
    expect(mockSaveRebalancerGroup).not.toHaveBeenCalled()
    permState.canWrite = true
  })
})
