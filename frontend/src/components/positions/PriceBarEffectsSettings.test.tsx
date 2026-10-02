import { describe, test, expect, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { PriceBarEffectsSettings } from './PriceBarEffectsSettings'
import { getPriceBarEffects } from './priceBarEffects'

beforeEach(() => localStorage.clear())

describe('PriceBarEffectsSettings', () => {
  test('toggle visible, sliders hidden while off', () => {
    render(<PriceBarEffectsSettings />)
    expect(screen.getByRole('switch', { name: 'Advanced price-bar effects' }).getAttribute('aria-checked')).toBe('false')
    expect(screen.queryByTestId('price-bar-effect-knobs')).toBeNull()
  })
  test('turning on reveals sliders; writes are persisted', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    expect(screen.getByTestId('price-bar-effect-knobs')).toBeTruthy()
    fireEvent.change(screen.getByRole('slider', { name: 'Heat' }), { target: { value: '55' } })
    expect(getPriceBarEffects().heat).toBe(55)
    fireEvent.change(screen.getByRole('combobox', { name: 'Pixel size' }), { target: { value: '6' } })
    expect(getPriceBarEffects().pixelSize).toBe(6)
    fireEvent.click(screen.getByRole('checkbox', { name: 'Drips' }))
    expect(getPriceBarEffects().drips).toBe(false)
  })
})
