import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import DCABudgetConfigForm from './DCABudgetConfigForm'

function renderForm(
  onChange: (config: Record<string, unknown>) => void,
  config: Record<string, unknown> = {},
  effectiveMaxDeals = 18,
) {
  return render(
    <DCABudgetConfigForm
      config={config}
      onChange={onChange}
      effectiveMaxDeals={effectiveMaxDeals}
    />
  )
}

function maxDealsInput(): HTMLInputElement {
  const label = screen.getByText('Max Concurrent Deals')
  const input = label.closest('div')?.querySelector('input[type="number"]')
  if (!input) throw new Error('max concurrent deals input not found')
  return input as HTMLInputElement
}

describe('DCABudgetConfigForm max concurrent deals', () => {
  it('allows saving a max larger than the eligible pair count', () => {
    const onChange = vi.fn()
    renderForm(onChange, {}, 18)

    fireEvent.change(maxDealsInput(), { target: { value: '171' } })

    expect(onChange).toHaveBeenCalled()
    const saved = onChange.mock.calls.at(-1)[0] as Record<string, unknown>
    expect(saved.max_concurrent_deals).toBe(171)
  })

  it('warns when the max exceeds the eligible pair count', () => {
    const onChange = vi.fn()
    renderForm(onChange, { max_concurrent_deals: 171 }, 18)

    expect(
      screen.getByText(/only 18 pairs are eligible/i)
    ).toBeInTheDocument()
  })

  it('shows no warning when within the eligible pair count', () => {
    const onChange = vi.fn()
    renderForm(onChange, { max_concurrent_deals: 10 }, 18)

    expect(
      screen.queryByText(/only 18 pairs are eligible/i)
    ).not.toBeInTheDocument()
  })
})
