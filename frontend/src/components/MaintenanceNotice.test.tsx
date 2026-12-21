import { describe, test, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MaintenanceNotice } from './MaintenanceNotice'
import { useMaintenanceWindow } from '../hooks/useMaintenanceWindow'

vi.mock('../hooks/useMaintenanceWindow', () => ({
  useMaintenanceWindow: vi.fn(),
}))

const EPISODE_A = '2026-12-19T15:00:00+00:00'
const EPISODE_B = '2026-12-26T15:00:00+00:00'
const KEY = 'coinbase-maintenance-dismissed-episode'

const setWindow = (active: boolean, startedAt: string | null = null) =>
  vi.mocked(useMaintenanceWindow).mockReturnValue({ active, startedAt })

describe('MaintenanceNotice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  test('renders nothing when no maintenance window is active', () => {
    setWindow(false)
    const { container } = render(<MaintenanceNotice />)
    expect(container.firstChild).toBeNull()
  })

  test('shows the runner and the episode modal while a window is active', () => {
    setWindow(true, EPISODE_A)
    render(<MaintenanceNotice />)
    expect(screen.getByText(/Coinbase Maintenance - Trading is temporarily paused/)).toBeTruthy()
    expect(screen.getByRole('dialog')).toBeTruthy()
    expect(screen.getByText('Coinbase is under maintenance')).toBeTruthy()
  })

  test('acknowledging dismisses the modal for the episode and keeps the runner', () => {
    setWindow(true, EPISODE_A)
    const { rerender } = render(<MaintenanceNotice />)
    fireEvent.click(screen.getByRole('button', { name: 'Got it' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(localStorage.getItem(KEY)).toBe(EPISODE_A)

    // A refetch of the same episode must not re-nag.
    rerender(<MaintenanceNotice />)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByText(/Coinbase Maintenance - Trading is temporarily paused/)).toBeTruthy()
  })

  test('an episode dismissed in a previous session shows only the runner', () => {
    localStorage.setItem(KEY, EPISODE_A)
    setWindow(true, EPISODE_A)
    render(<MaintenanceNotice />)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByText(/Coinbase Maintenance - Trading is temporarily paused/)).toBeTruthy()
  })

  test('the next distinct episode shows the modal again', () => {
    localStorage.setItem(KEY, EPISODE_A)
    setWindow(true, EPISODE_B)
    render(<MaintenanceNotice />)
    expect(screen.getByRole('dialog')).toBeTruthy()
  })
})
