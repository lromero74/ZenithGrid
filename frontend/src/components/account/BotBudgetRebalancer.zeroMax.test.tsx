import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, test, vi } from 'vitest'

import { BotBudgetRebalancer } from './BotBudgetRebalancer'
import { getRebalancerState } from '../../services/botRebalancerApi'

vi.mock('../../services/botRebalancerApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/botRebalancerApi')>()
  return {
    ...actual,
    getRebalancerState: vi.fn(),
    saveRebalancerGroup: vi.fn(),
  }
})

vi.mock('../../contexts/ConfirmContext', () => ({
  useConfirm: () => vi.fn(),
}))

vi.mock('../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: vi.fn() }),
}))

vi.mock('../../hooks/usePermission', () => ({
  usePermission: () => true,
}))

const mockGetRebalancerState = vi.mocked(getRebalancerState)

// M7: a group whose max_total_pct is 0 (new/unconfigured) must not
// divide by it — the total bar rendered at 100% (x/0 → Infinity,
// clamped) and the live marker got NaN positions.
describe('BotBudgetRebalancer zero max_total_pct (M7)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
  })

  test('zero ceiling renders a 0% bar and no NaN/Infinity anywhere', async () => {
    mockGetRebalancerState.mockResolvedValue([{
      base_currency: 'USDC',
      max_total_pct: 0,
      overweight_tolerance_pct: 5,
      enabled: true,
      adaptive_enabled: false,
      max_floor_pct: 0,
      dynamic_max_enabled: false,
      dynamic_max_suggest_only: false,
      effective_max_pct: null,
      stress: null,
      calm_streak: null,
      dynamic_max_state: null,
      bots: [{
        id: 1,
        name: 'Bot 1',
        is_active: false,
        budget_percentage: 25,
        bot_rebalancer_enabled: true,
        bot_rebalancer_target_pct: 50,
        rebalancer_bot_overweight: false,
        quote_currency: 'USDC',
        open_positions_count: 0,
      }],
    }])
    const { container } = render(<BotBudgetRebalancer accountId={1} />)
    fireEvent.click(await screen.findByText('USDC Bots'))

    // The group total bar(s) render at 0% width — not the 100% the
    // x/0 → Infinity → Math.min(100, …) path used to produce.
    await waitFor(() => {
      const bars = container.querySelectorAll<HTMLElement>('.h-2 > div')
      expect(bars.length).toBeGreaterThan(0)
      bars.forEach((bar) => expect(bar.style.width).toBe('0%'))
    })
    expect(container.innerHTML).not.toContain('NaN')
    expect(container.innerHTML).not.toContain('Infinity')
  })
})
