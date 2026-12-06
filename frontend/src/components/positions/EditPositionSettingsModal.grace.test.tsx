import { describe, test, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { EditPositionSettingsModal } from './EditPositionSettingsModal'

const updateSettings = vi.fn()
vi.mock('../../services/api', () => ({
  positionsApi: { updateSettings: (...args: unknown[]) => updateSettings(...args) },
}))

const makePosition = (deployed: number, max = 4, grace = 1) =>
  ({
    id: 7,
    safety_orders_deployed: deployed,
    trade_count: deployed + 1,
    strategy_config_snapshot: {
      take_profit_percentage: 1.5,
      max_safety_orders: max,
      grace_safety_orders: grace,
      trailing_take_profit: false,
      trailing_tp_deviation: 0.5,
      stop_loss_enabled: false,
      stop_loss_percentage: -10,
    },
  }) as never

describe('EditPositionSettingsModal: add grace orders', () => {
  beforeEach(() => {
    updateSettings.mockReset()
    updateSettings.mockResolvedValue({ message: 'ok' })
  })
  afterEach(() => cleanup())

  test('shows the add-grace stepper only when deployed >= max safety orders', () => {
    const { unmount } = render(
      <EditPositionSettingsModal position={makePosition(3)} onClose={() => {}} onSuccess={() => {}} />
    )
    expect(screen.queryByTestId('add-grace-section')).toBeNull()
    unmount()

    render(
      <EditPositionSettingsModal position={makePosition(4)} onClose={() => {}} onSuccess={() => {}} />
    )
    expect(screen.getByTestId('add-grace-section')).toBeTruthy()
    expect(screen.getByText(/New orders inherit the latest order's entry conditions/)).toBeTruthy()
  })

  test('submitting sends add_grace_orders and no max_safety_orders', async () => {
    render(
      <EditPositionSettingsModal position={makePosition(4)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('add-grace-section').querySelector('input') as HTMLInputElement
    fireEvent.change(grace, { target: { value: '2' } })
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [id, body] = updateSettings.mock.calls[0]
    expect(id).toBe(7)
    expect(body).toEqual({ add_grace_orders: 2 })
    expect(body).not.toHaveProperty('max_safety_orders')
  })
})
