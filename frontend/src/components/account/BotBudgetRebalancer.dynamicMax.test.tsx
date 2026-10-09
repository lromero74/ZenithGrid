import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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

function dynamicGroup(overrides = {}) {
  return [{
    base_currency: 'USDC',
    max_total_pct: 100,
    overweight_tolerance_pct: 5,
    enabled: true,
    adaptive_enabled: false,
    max_floor_pct: 60,
    dynamic_max_enabled: true,
    dynamic_max_suggest_only: true,
    effective_max_pct: 80,
    stress: 0.5,
    calm_streak: 2,
    dynamic_max_state: 'tightening',
    bots: [],
    ...overrides,
  }]
}

async function expandUsdc() {
  fireEvent.click(await screen.findByText('USDC Bots'))
  expect(await screen.findByText('Dynamic max')).toBeInTheDocument()
}

describe('BotBudgetRebalancer dynamic max', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    permState.canWrite = true
  })

  test('renders status line from mocked GET state', async () => {
    mockGetRebalancerState.mockResolvedValue(dynamicGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    expect(screen.getByText(/Dynamic max 80\.0% of 100% ceiling/)).toBeInTheDocument()
    expect(screen.getByText(/stress 0\.50/)).toBeInTheDocument()
    expect(screen.getByText(/tightening/)).toBeInTheDocument()
    expect(screen.getByText(/calm streak 2/)).toBeInTheDocument()
    expect(screen.getByText('suggest-only')).toBeInTheDocument()
    expect(await screen.findByDisplayValue('60')).toBeInTheDocument()
  })

  test('leaving suggest-only preview requires confirm', async () => {
    mockGetRebalancerState.mockResolvedValue(dynamicGroup())
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()
    const toggle = screen.getByRole('switch', { name: 'Suggest-only preview for USDC group' })

    // Declining keeps preview mode.
    mockConfirm.mockResolvedValueOnce(false)
    fireEvent.click(toggle)
    await waitFor(() => expect(mockConfirm).toHaveBeenCalledTimes(1))
    expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Enforce dynamic max?',
      confirmLabel: 'Enforce',
    }))
    const message = mockConfirm.mock.calls[0][0].message as string
    expect(message).toMatch(/real money/i)
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    // Accepting turns enforcement on.
    mockConfirm.mockResolvedValueOnce(true)
    fireEvent.click(toggle)
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'))
    expect(mockConfirm).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('suggest-only')).not.toBeInTheDocument()
  })

  test('save payload carries floor, enabled, and suggest-only', async () => {
    mockGetRebalancerState.mockResolvedValue(dynamicGroup())
    mockSaveRebalancerGroup.mockResolvedValue([])
    mockConfirm.mockResolvedValue(true)
    render(<BotBudgetRebalancer accountId={1} />)
    await expandUsdc()

    const floorInput = await screen.findByDisplayValue('60')
    fireEvent.change(floorInput, { target: { value: '70' } })
    fireEvent.blur(floorInput)

    fireEvent.click(screen.getByRole('switch', { name: 'Suggest-only preview for USDC group' }))
    await waitFor(() => expect(mockConfirm).toHaveBeenCalledTimes(1))

    fireEvent.click(await screen.findByRole('button', { name: 'Save USDC Group' }))
    await waitFor(() => expect(mockSaveRebalancerGroup).toHaveBeenCalledTimes(1))
    expect(mockSaveRebalancerGroup).toHaveBeenCalledWith(
      expect.objectContaining({
        max_floor_pct: 70,
        dynamic_max_enabled: true,
        dynamic_max_suggest_only: false,
      })
    )
  })

  test('no enforcement UI when dynamic max is disabled', async () => {
    mockGetRebalancerState.mockResolvedValue(dynamicGroup({ dynamic_max_enabled: false }))
    render(<BotBudgetRebalancer accountId={1} />)
    fireEvent.click(await screen.findByText('USDC Bots'))
    expect(await screen.findByText('Dynamic max')).toBeInTheDocument()

    expect(screen.queryByText(/of 100% ceiling/)).not.toBeInTheDocument()
    expect(screen.queryByText('Dynamic Max Floor (%)')).not.toBeInTheDocument()
    expect(screen.queryByRole('switch', { name: 'Suggest-only preview for USDC group' })).not.toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Dynamic max for USDC group' })).toHaveAttribute('aria-checked', 'false')
  })
})
