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

describe('EditPositionSettingsModal: grace total control', () => {
  beforeEach(() => {
    updateSettings.mockReset()
    updateSettings.mockResolvedValue({ message: 'ok' })
  })
  afterEach(() => cleanup())

  test('shows the grace section only when exhausted or grace is already set', () => {
    const { unmount } = render(
      <EditPositionSettingsModal position={makePosition(3, 4, 0)} onClose={() => {}} onSuccess={() => {}} />
    )
    expect(screen.queryByTestId('grace-section')).toBeNull()
    unmount()

    // Exhausted deal: section shows.
    render(
      <EditPositionSettingsModal position={makePosition(4)} onClose={() => {}} onSuccess={() => {}} />
    )
    expect(screen.getByTestId('grace-section')).toBeTruthy()
    expect(screen.getByText(/New orders inherit the latest order's entry conditions/)).toBeTruthy()
    cleanup()

    // Not exhausted but grace set (test leftovers): section shows so it can be trimmed.
    render(
      <EditPositionSettingsModal position={makePosition(2, 4, 3)} onClose={() => {}} onSuccess={() => {}} />
    )
    expect(screen.getByTestId('grace-section')).toBeTruthy()
  })

  test('control shows the current grace total and resulting ceiling', () => {
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 2)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    expect(grace.value).toBe('2')
    expect(screen.getByText(/Resulting ceiling: 4 max \+ 2 grace = 6 safety orders/)).toBeTruthy()
  })

  test('submitting a new total sends absolute grace_safety_orders, never add_grace_orders', async () => {
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 1)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    fireEvent.change(grace, { target: { value: '5' } })
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [id, body] = updateSettings.mock.calls[0]
    expect(id).toBe(7)
    expect(body).toEqual({ grace_safety_orders: 5 })
    expect(body).not.toHaveProperty('add_grace_orders')
    expect(body).not.toHaveProperty('max_safety_orders')
  })

  test('reducing grace back to zero sends an explicit zero', async () => {
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 3)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    fireEvent.change(grace, { target: { value: '0' } })
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [, body] = updateSettings.mock.calls[0]
    expect(body).toEqual({ grace_safety_orders: 0 })
  })

  test('+1 quick-add bumps the total and submits the absolute value', async () => {
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 1)} onClose={() => {}} onSuccess={() => {}} />
    )
    fireEvent.click(screen.getByText('+1'))
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    expect(grace.value).toBe('2')
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [, body] = updateSettings.mock.calls[0]
    expect(body).toEqual({ grace_safety_orders: 2 })
    expect(body).not.toHaveProperty('add_grace_orders')
  })

  test('backend 400 (over ceiling) surfaces its message', async () => {
    updateSettings.mockRejectedValue({ response: { data: { detail: 'safety order ceiling 101 exceeds the maximum of 100' } } })
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 1)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    fireEvent.change(grace, { target: { value: '97' } })
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(
      screen.getByText(/safety order ceiling 101 exceeds the maximum of 100/)
    ).toBeTruthy())
  })
})

describe('EditPositionSettingsModal: grace clear-to-zero blur race', () => {
  beforeEach(() => {
    updateSettings.mockReset()
    updateSettings.mockResolvedValue({ message: 'ok' })
  })
  afterEach(() => cleanup())

  test('clearing grace then saving without blur sends an explicit zero', async () => {
    render(
      <EditPositionSettingsModal
        position={makePosition(4, 4, 8)}
        onClose={() => {}}
        onSuccess={() => {}}
      />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    expect(grace.value).toBe('8')
    fireEvent.change(grace, { target: { value: '' } })
    // No blur before the click: the cleared value must count as a change.
    expect((screen.getByText('Save Changes') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [, body] = updateSettings.mock.calls[0]
    expect(body).toEqual({ grace_safety_orders: 0 })
  })

  test('blurring a cleared grace field does not resurrect the old value', async () => {
    render(
      <EditPositionSettingsModal
        position={makePosition(4, 4, 8)}
        onClose={() => {}}
        onSuccess={() => {}}
      />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    fireEvent.change(grace, { target: { value: '' } })
    // Real browsers blur (mousedown) before the Save click handler runs: the
    // cleared value must survive the blur instead of resetting to 8, or the
    // submit sends an empty request (backend 400 "No settings provided").
    fireEvent.blur(grace)
    expect(grace.value).toBe('')
    expect((screen.getByText('Save Changes') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [, body] = updateSettings.mock.calls[0]
    expect(body).toEqual({ grace_safety_orders: 0 })
  })
})

describe('EditPositionSettingsModal: grace default is unchanged', () => {
  beforeEach(() => {
    updateSettings.mockReset()
    updateSettings.mockResolvedValue({ message: 'ok' })
  })
  afterEach(() => cleanup())

  test('an exhausted deal starts with no changes: Save is disabled', () => {
    render(
      <EditPositionSettingsModal position={makePosition(4, 4, 1)} onClose={() => {}} onSuccess={() => {}} />
    )
    const grace = screen.getByTestId('grace-section').querySelector('input') as HTMLInputElement
    expect(grace.value).toBe('1')
    expect((screen.getByText('Save Changes') as HTMLButtonElement).disabled).toBe(true)
  })

  test('changing only take-profit on an exhausted deal sends no grace fields', async () => {
    render(
      <EditPositionSettingsModal position={makePosition(4)} onClose={() => {}} onSuccess={() => {}} />
    )
    const tp = screen.getByDisplayValue('1.5') as HTMLInputElement
    fireEvent.change(tp, { target: { value: '2.5' } })
    fireEvent.click(screen.getByText('Save Changes'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledTimes(1))
    const [, body] = updateSettings.mock.calls[0]
    expect(body).toEqual({ take_profit_percentage: 2.5 })
    expect(body).not.toHaveProperty('grace_safety_orders')
    expect(body).not.toHaveProperty('add_grace_orders')
  })
})
