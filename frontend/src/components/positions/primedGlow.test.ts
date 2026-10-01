import { describe, test, expect } from 'vitest'
import {
  PRIMED_GLOW_EVENT,
  isPrimedGlowEnabled,
  setPrimedGlowEnabled,
} from './primedGlow'

describe('primedGlow preference', () => {
  test('defaults on, persists, and broadcasts', () => {
    localStorage.clear()
    expect(isPrimedGlowEnabled()).toBe(true)

    let events = 0
    const onChange = () => {
      events += 1
    }
    window.addEventListener(PRIMED_GLOW_EVENT, onChange)

    setPrimedGlowEnabled(false)
    expect(localStorage.getItem('pricebar-primed-glow')).toBe('off')
    expect(isPrimedGlowEnabled()).toBe(false)

    setPrimedGlowEnabled(true)
    expect(isPrimedGlowEnabled()).toBe(true)
    expect(events).toBe(2)

    window.removeEventListener(PRIMED_GLOW_EVENT, onChange)
  })
})
