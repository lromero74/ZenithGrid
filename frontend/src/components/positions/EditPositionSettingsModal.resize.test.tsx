import { describe, test, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { EditPositionSettingsModal } from './EditPositionSettingsModal'

const updateSettings = vi.fn()
const resizeBudget = vi.fn()
vi.mock('../../services/api', () => ({
  positionsApi: {
    updateSettings: (...args: unknown[]) => updateSettings(...args),
    resizeBudget: (...args: unknown[]) => resizeBudget(...args),
  },
}))

const makePosition = (max = 2) =>
  ({
    id: 7,
    safety_orders_deployed: 0,
    trade_count: 1,
    strategy_config_snapshot: {
      take_profit_percentage: 1.5,
      max_safety_orders: max,
      grace_safety_orders: 0,
      trailing_take_profit: false,
      trailing_tp_deviation: 0.5,
      stop_loss_enabled: false,
      stop_loss_percentage: -10,
    },
  }) as never

const changeMaxSafetyOrders = (to: string) => {
  const maxInput = screen.getByDisplayValue('2') as HTMLInputElement
  fireEvent.change(maxInput, { target: { value: to } })
  fireEvent.click(screen.getByText('Save Changes'))
}

describe('EditPositionSettingsModal: budget resize prompt', () => {
  beforeEach(() => {
    updateSettings.mockReset()
    resizeBudget.mockReset()
    updateSettings.mockResolvedValue({ message: 'ok' })
    resizeBudget.mockResolvedValue({
      message: 'Position 7 budget resized',
      position_id: 7,
      old_max: 0.03,
      new_max: 0.06,
      quote_currency: 'BTC',
    })
  })
  afterEach(() => cleanup())

  test('budget-math save shows old→new with Apply / Keep-current actions', async () => {
    updateSettings.mockResolvedValue({
      message: 'ok',
      budget_recommendation: { old_budget: 0.03, recommended_budget: 0.06 },
    })
    const onSuccess = vi.fn()
    render(
      <EditPositionSettingsModal
        position={makePosition()}
        onClose={() => {}}
        onSuccess={onSuccess}
      />
    )
    changeMaxSafetyOrders('5')

    await waitFor(() =>
      expect(screen.getByTestId('budget-recommendation')).toBeTruthy()
    )
    const panel = screen.getByTestId('budget-recommendation')
    expect(panel.textContent).toContain('0.03000000')
    expect(panel.textContent).toContain('0.06000000')
    expect(screen.getByText('Apply recommended budget')).toBeTruthy()
    expect(screen.getByText('Keep current budget')).toBeTruthy()
    // Nothing written yet: the prompt is the only thing shown.
    expect(resizeBudget).not.toHaveBeenCalled()
    expect(onSuccess).not.toHaveBeenCalled()
  })

  test('Apply hits resize and closes with the applied budget', async () => {
    updateSettings.mockResolvedValue({
      message: 'ok',
      budget_recommendation: { old_budget: 0.03, recommended_budget: 0.06 },
    })
    const onSuccess = vi.fn()
    const onClose = vi.fn()
    render(
      <EditPositionSettingsModal
        position={makePosition()}
        onClose={onClose}
        onSuccess={onSuccess}
      />
    )
    changeMaxSafetyOrders('5')
    await waitFor(() =>
      expect(screen.getByTestId('budget-recommendation')).toBeTruthy()
    )

    fireEvent.click(screen.getByText('Apply recommended budget'))
    await waitFor(() => expect(resizeBudget).toHaveBeenCalledTimes(1))
    expect(resizeBudget).toHaveBeenCalledWith(7)
    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1), {
      timeout: 3000,
    })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  test('Keep-current writes nothing and closes', async () => {
    updateSettings.mockResolvedValue({
      message: 'ok',
      budget_recommendation: { old_budget: 0.03, recommended_budget: 0.06 },
    })
    const onSuccess = vi.fn()
    const onClose = vi.fn()
    render(
      <EditPositionSettingsModal
        position={makePosition()}
        onClose={onClose}
        onSuccess={onSuccess}
      />
    )
    changeMaxSafetyOrders('5')
    await waitFor(() =>
      expect(screen.getByTestId('budget-recommendation')).toBeTruthy()
    )

    fireEvent.click(screen.getByText('Keep current budget'))
    expect(resizeBudget).not.toHaveBeenCalled()
    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1), {
      timeout: 3000,
    })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  test('save without a recommendation shows no prompt', async () => {
    const onSuccess = vi.fn()
    render(
      <EditPositionSettingsModal
        position={makePosition()}
        onClose={() => {}}
        onSuccess={onSuccess}
      />
    )
    const tp = screen.getByDisplayValue('1.5') as HTMLInputElement
    fireEvent.change(tp, { target: { value: '2.5' } })
    fireEvent.click(screen.getByText('Save Changes'))

    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1), {
      timeout: 3000,
    })
    expect(screen.queryByTestId('budget-recommendation')).toBeNull()
    expect(resizeBudget).not.toHaveBeenCalled()
  })
})
