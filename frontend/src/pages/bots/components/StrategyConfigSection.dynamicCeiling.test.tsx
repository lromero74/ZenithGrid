import React from 'react'
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import { DynamicSoftCeilingControls } from './StrategyConfigSection'
import {
  DYNAMIC_SOFT_CEILING,
  resolveDynamicWindowDays,
  getDynamicCeilingStatus,
} from './dynamicSoftCeiling'
import type { StrategyConfig } from '../../../types'

function renderControls(
  onParamChange: (name: string, value: unknown) => void,
  config: StrategyConfig = {},
  backendEffectiveCeiling?: number | null,
) {
  return render(
    <DynamicSoftCeilingControls
      config={config}
      backendEffectiveCeiling={backendEffectiveCeiling ?? null}
      onParamChange={onParamChange}
    />,
  )
}

function windowInput(): HTMLInputElement {
  const input = screen.getByLabelText(/trading history window/i)
  return input as HTMLInputElement
}

function renderStateful(
  initial: StrategyConfig = {},
  backendEffectiveCeiling?: number | null,
) {
  const onParamChange = vi.fn()
  function Host() {
    const [config, setConfig] =
      React.useState<StrategyConfig>(initial)
    return (
      <DynamicSoftCeilingControls
        config={config}
        backendEffectiveCeiling={backendEffectiveCeiling ?? null}
        onParamChange={(name, value) => {
          onParamChange(name, value)
          setConfig((prev) => ({ ...prev, [name]: value }))
        }}
      />
    )
  }
  render(<Host />)
  return { onParamChange }
}

// ─── Constants ───────────────────────────────────────────────────────────────

describe('DYNAMIC_SOFT_CEILING', () => {
  it('matches the backend contract (keys, default 30, range 7-90)', () => {
    expect(DYNAMIC_SOFT_CEILING.enabledKey).toBe('dynamic_soft_ceiling')
    expect(DYNAMIC_SOFT_CEILING.windowKey).toBe(
      'dynamic_soft_ceiling_window_days',
    )
    expect(DYNAMIC_SOFT_CEILING.defaultWindowDays).toBe(30)
    expect(DYNAMIC_SOFT_CEILING.minWindowDays).toBe(7)
    expect(DYNAMIC_SOFT_CEILING.maxWindowDays).toBe(90)
  })
})

// ─── resolveDynamicWindowDays ────────────────────────────────────────────────

describe('resolveDynamicWindowDays', () => {
  it('defaults to 30 when unset', () => {
    expect(resolveDynamicWindowDays({})).toBe(30)
  })

  it('clamps below 7 and above 90', () => {
    expect(resolveDynamicWindowDays({ dynamic_soft_ceiling_window_days: 2 })).toBe(7)
    expect(resolveDynamicWindowDays({ dynamic_soft_ceiling_window_days: 200 })).toBe(90)
  })

  it('passes through in-range values', () => {
    expect(resolveDynamicWindowDays({ dynamic_soft_ceiling_window_days: 45 })).toBe(45)
  })
})

// ─── getDynamicCeilingStatus ─────────────────────────────────────────────────

describe('getDynamicCeilingStatus', () => {
  it('is hidden until dynamic is enabled', () => {
    const s = getDynamicCeilingStatus({}, null)
    expect(s.enabled).toBe(false)
    expect(s.showNoopHint).toBe(false)
    expect(s.showCap).toBe(false)
  })

  it('shows the noop hint when dynamic is on without the soft ceiling', () => {
    const s = getDynamicCeilingStatus({ dynamic_soft_ceiling: true }, null)
    expect(s.showNoopHint).toBe(true)
    expect(s.showCap).toBe(false)
  })

  it('shows the backend cap once both are on, never defaulting to 0', () => {
    const s = getDynamicCeilingStatus(
      { dynamic_soft_ceiling: true, enable_soft_ceiling: true },
      5,
    )
    expect(s.showCap).toBe(true)
    expect(s.cap).toBe(5)
    const learning = getDynamicCeilingStatus(
      { dynamic_soft_ceiling: true, enable_soft_ceiling: true },
      null,
    )
    expect(learning.showCap).toBe(true)
    expect(learning.cap).toBeNull()
  })
})

// ─── DynamicSoftCeilingControls ──────────────────────────────────────────────

describe('DynamicSoftCeilingControls', () => {
  it('is off by default and enabling seeds the 30-day window', () => {
    const onParamChange = vi.fn()
    renderControls(onParamChange, {})
    const toggle = screen.getByRole('checkbox', { name: /dynamic soft ceiling/i })
    expect(toggle).not.toBeChecked()
    fireEvent.click(toggle)
    expect(onParamChange).toHaveBeenCalledWith('dynamic_soft_ceiling', true)
    expect(onParamChange).toHaveBeenCalledWith(
      'dynamic_soft_ceiling_window_days',
      30,
    )
  })

  it('writes the window days and clamps to 7-90 on blur', () => {
    const { onParamChange } = renderStateful({ dynamic_soft_ceiling: true })
    fireEvent.change(windowInput(), { target: { value: '45' } })
    expect(onParamChange).toHaveBeenCalledWith(
      'dynamic_soft_ceiling_window_days',
      45,
    )
    fireEvent.change(windowInput(), { target: { value: '200' } })
    fireEvent.blur(windowInput())
    expect(onParamChange).toHaveBeenCalledWith(
      'dynamic_soft_ceiling_window_days',
      90,
    )
    expect(windowInput().value).toBe('90')
  })

  it('hints that dynamic does nothing until the soft ceiling is on', () => {
    renderControls(vi.fn(), { dynamic_soft_ceiling: true, enable_soft_ceiling: false })
    expect(
      screen.getByText(/does nothing until the soft ceiling is on/i),
    ).toBeInTheDocument()
  })

  it('shows the live dynamic cap from the backend read path', () => {
    renderControls(
      vi.fn(),
      { dynamic_soft_ceiling: true, enable_soft_ceiling: true },
      5,
    )
    expect(screen.getByText(/current dynamic cap: 5/i)).toBeInTheDocument()
  })

  it('shows a learning state — never 0 — for new bots without a cap yet', () => {
    const { container } = renderControls(
      vi.fn(),
      { dynamic_soft_ceiling: true, enable_soft_ceiling: true },
      null,
    )
    expect(screen.getByText(/learning from recent trading/i)).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/cap[^.]*\b0\b/)
  })
})
