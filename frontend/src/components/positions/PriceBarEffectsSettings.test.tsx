import { describe, test, expect, beforeEach } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { PriceBarEffectsSettings } from './PriceBarEffectsSettings'
import { DEFAULT_PRICE_BAR_EFFECTS, getPriceBarEffects } from './priceBarEffects'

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
  test('full fire scale: ATR by default, switching to target swaps the slider and persists', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('slider', { name: 'Full fire at (x ATR above the bag price)' }), { target: { value: '4.5' } })
    expect(getPriceBarEffects().fullFireAtr).toBe(4.5)
    fireEvent.change(screen.getByRole('combobox', { name: 'Full fire scale' }), { target: { value: 'target' } })
    expect(getPriceBarEffects().fireMode).toBe('target')
    fireEvent.change(screen.getByRole('slider', { name: 'Full fire at (x target)' }), { target: { value: '3.5' } })
    expect(getPriceBarEffects().fullFireTarget).toBe(3.5)
  })
  test('controls are grouped into General / Fire / Ice', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    const g = within(screen.getByRole('group', { name: 'General' }))
    expect(g.getByRole('combobox', { name: 'Pixel size' })).toBeTruthy()
    expect(g.getByRole('slider', { name: 'Speed' })).toBeTruthy()
    const f = within(screen.getByRole('group', { name: 'Fire (profit)' }))
    for (const n of ['Heat', 'Flame height', 'Tip heat (0 = even)', 'Full fire at (x ATR above the bag price)']) {
      expect(f.getByRole('slider', { name: n })).toBeTruthy()
    }
    expect(f.getByRole('combobox', { name: 'Full fire scale' })).toBeTruthy()
    const i = within(screen.getByRole('group', { name: 'Ice (loss)' }))
    for (const n of ['Icicle length', 'Fully frozen at (% loss)']) {
      expect(i.getByRole('slider', { name: n })).toBeTruthy()
    }
    expect(i.getByRole('combobox', { name: 'Freeze scale' })).toBeTruthy()
    for (const n of ['Drips', 'Snow motes', 'Cracks when frozen']) {
      expect(i.getByRole('checkbox', { name: n })).toBeTruthy()
    }
  })
  test('only the active scale slider is shown', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'Full fire scale' }), { target: { value: 'atr' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'Freeze scale' }), { target: { value: 'atr' } })
    expect(screen.queryByRole('slider', { name: 'Full fire at (x target)' })).toBeNull()
    expect(screen.queryByRole('slider', { name: 'Fully frozen at (% loss)' })).toBeNull()
    expect(screen.getAllByRole('slider', { name: /Full fire at|Fully frozen at/ })).toHaveLength(2)
  })
  test('toggling enabled off and back on preserves other settings', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('slider', { name: 'Heat' }), { target: { value: '55' } })
    fireEvent.change(screen.getByRole('slider', { name: 'Flame height' }), { target: { value: '6' } })
    expect(getPriceBarEffects().heat).toBe(55)
    expect(getPriceBarEffects().flameHeight).toBe(6)
    // Toggle off
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    expect(screen.queryByTestId('price-bar-effect-knobs')).toBeNull()
    // Toggle back on
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    expect(screen.getByTestId('price-bar-effect-knobs')).toBeTruthy()
    // Verify settings are preserved
    expect(getPriceBarEffects().heat).toBe(55)
    expect(getPriceBarEffects().flameHeight).toBe(6)
  })
  test('reset button is labelled honestly and its tooltip says the on/off choice is kept', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    const btn = screen.getByTestId('reset-to-defaults-button')
    expect(btn).toHaveTextContent('Reset effect settings')
    expect(btn).not.toHaveTextContent('Reset to defaults')
    expect(btn).toHaveAttribute('title', 'Restores the defaults; your on/off choice is kept')
  })

  test('reset button resets all settings to defaults except enabled flag', () => {
    render(<PriceBarEffectsSettings />)
    fireEvent.click(screen.getByRole('switch', { name: 'Advanced price-bar effects' }))
    fireEvent.change(screen.getByRole('slider', { name: 'Heat' }), { target: { value: '55' } })
    fireEvent.change(screen.getByRole('slider', { name: 'Flame height' }), { target: { value: '6' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'Pixel size' }), { target: { value: '6' } })
    fireEvent.change(screen.getByRole('slider', { name: 'Speed' }), { target: { value: '1.5' } })
    expect(getPriceBarEffects().heat).toBe(55)
    expect(getPriceBarEffects().flameHeight).toBe(6)
    expect(getPriceBarEffects().pixelSize).toBe(6)
    expect(getPriceBarEffects().speed).toBe(1.5)
    // Click reset button
    fireEvent.click(screen.getByTestId('reset-to-defaults-button'))
    // Verify all settings except enabled are reset to defaults
    const settings = getPriceBarEffects()
    expect(settings.enabled).toBe(true)
    expect(settings.heat).toBe(DEFAULT_PRICE_BAR_EFFECTS.heat)
    expect(settings.flameHeight).toBe(DEFAULT_PRICE_BAR_EFFECTS.flameHeight)
    expect(settings.pixelSize).toBe(DEFAULT_PRICE_BAR_EFFECTS.pixelSize)
    expect(settings.speed).toBe(DEFAULT_PRICE_BAR_EFFECTS.speed)
    expect(settings.tipHeat).toBe(DEFAULT_PRICE_BAR_EFFECTS.tipHeat)
    expect(settings.iceLength).toBe(DEFAULT_PRICE_BAR_EFFECTS.iceLength)
    expect(settings.fullFreezePct).toBe(DEFAULT_PRICE_BAR_EFFECTS.fullFreezePct)
    expect(settings.freezeMode).toBe(DEFAULT_PRICE_BAR_EFFECTS.freezeMode)
    expect(settings.fullFreezeAtr).toBe(DEFAULT_PRICE_BAR_EFFECTS.fullFreezeAtr)
    expect(settings.fireMode).toBe(DEFAULT_PRICE_BAR_EFFECTS.fireMode)
    expect(settings.fullFireTarget).toBe(DEFAULT_PRICE_BAR_EFFECTS.fullFireTarget)
    expect(settings.fullFireAtr).toBe(DEFAULT_PRICE_BAR_EFFECTS.fullFireAtr)
    expect(settings.drips).toBe(DEFAULT_PRICE_BAR_EFFECTS.drips)
    expect(settings.snow).toBe(DEFAULT_PRICE_BAR_EFFECTS.snow)
    expect(settings.cracks).toBe(DEFAULT_PRICE_BAR_EFFECTS.cracks)
  })
})
