import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import { SoftBlockControls } from './SoftBlockOverlay'
import type { SoftBlockController } from './useSoftBlock'

function stubSb(enabled: boolean): SoftBlockController {
  return {
    effectiveEnabled: enabled,
    nText: '2',
    setNFocused: vi.fn(),
    handleNChange: vi.fn(),
    commitN: vi.fn(),
    commitEnabled: vi.fn(),
    saveError: false,
    retrySave: vi.fn(),
  } as unknown as SoftBlockController
}

describe('SoftBlockControls N input while toggle is off', () => {
  test('N control is disabled with an honest no-effect hint while off', () => {
    render(<SoftBlockControls sb={stubSb(false)} />)
    const input = screen.getByLabelText(/soft-block N/i) as HTMLInputElement
    expect(input.disabled).toBe(true)
    expect(
      screen.getByText(/no effect while (soft-block is )?off/i),
    ).toBeInTheDocument()
  })

  test('N control behaves as today while on: enabled, no hint', () => {
    render(<SoftBlockControls sb={stubSb(true)} />)
    const input = screen.getByLabelText(/soft-block N/i) as HTMLInputElement
    expect(input.disabled).toBe(false)
    expect(input.value).toBe('2')
    expect(
      screen.queryByText(/no effect while (soft-block is )?off/i),
    ).not.toBeInTheDocument()
  })
})
