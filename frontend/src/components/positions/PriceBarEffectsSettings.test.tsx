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
  test('freeze scale: percent by default, switching to ATR swaps the slider and persists', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('slider', { name: 'Fully frozen at (% loss)' }), { target: { value: '12' } })
    expect(getPriceBarEffects().fullFreezePct).toBe(12)
    fireEvent.change(screen.getByRole('combobox', { name: 'Freeze scale' }), { target: { value: 'atr' } })
    expect(getPriceBarEffects().freezeMode).toBe('atr')
    fireEvent.change(screen.getByRole('slider', { name: 'Fully frozen at (x ATR)' }), { target: { value: '4.5' } })
    expect(getPriceBarEffects().fullFreezeAtr).toBe(4.5)
  })
  test('full fire scale: target multiple by default, switching to ATR swaps the slider and persists', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('slider', { name: 'Full fire at (x target)' }), { target: { value: '3.5' } })
    expect(getPriceBarEffects().fullFireTarget).toBe(3.5)
    fireEvent.change(screen.getByRole('combobox', { name: 'Full fire scale' }), { target: { value: 'atr' } })
    expect(getPriceBarEffects().fireMode).toBe('atr')
    fireEvent.change(screen.getByRole('slider', { name: 'Full fire at (x ATR above target)' }), { target: { value: '4.5' } })
    expect(getPriceBarEffects().fullFireAtr).toBe(4.5)
  })
})
