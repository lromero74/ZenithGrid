import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { BudgetSection } from './BudgetSection'
import { StrategyConfigSection } from './StrategyConfigSection'
import { getDefaultFormData } from '../../../components/bots'
import type { BotFormData } from '../../../components/bots'
import type { StrategyDefinition } from '../../../types'

// The Bot Budget Rebalancer writes budget_percentage rounded to 2 decimals
// (e.g. 33.33). A number input whose step does not allow 2 decimals makes the
// browser's native stepMismatch validation block the whole bot-editor form
// submit, so every Budget Percentage input must accept 2-decimal values.

const AI_STRATEGY: StrategyDefinition = {
  id: 'ai_autonomous',
  name: 'AI Autonomous',
  description: 'AI driven bot',
  parameters: [
    {
      name: 'ai_model',
      display_name: 'AI Model',
      description: 'Model to use',
      default: 'claude',
      type: 'string',
      group: 'AI Configuration',
    },
  ],
}

function makeFormData(budgetPercentage: number | undefined): BotFormData {
  return {
    ...getDefaultFormData(),
    strategy_type: 'ai_autonomous',
    product_ids: ['ETH-USD'],
    budget_percentage: budgetPercentage,
  }
}

function inputForLabel(): HTMLInputElement {
  const label = screen.getByText(/^Budget Percentage/)
  const input = label.parentElement?.querySelector('input[type="number"]')
  if (!input) throw new Error('Budget Percentage number input not found')
  return input as HTMLInputElement
}

interface Surface {
  name: string
  renderWith: (budgetPercentage: number | undefined) => void
}

const SURFACES: Surface[] = [
  {
    name: 'BudgetSection',
    renderWith: (budgetPercentage) => {
      render(
        <BudgetSection
          formData={makeFormData(budgetPercentage)}
          setFormData={vi.fn()}
        />,
      )
    },
  },
  {
    name: 'StrategyConfigSection (Bot Budget Allocation)',
    renderWith: (budgetPercentage) => {
      render(
        <StrategyConfigSection
          formData={makeFormData(budgetPercentage)}
          setFormData={vi.fn()}
          selectedStrategy={AI_STRATEGY}
          handleParamChange={vi.fn()}
          effectiveMaxDeals={1}
        />,
      )
    },
  },
]

describe.each(SURFACES)('Budget Percentage input in $name', ({ renderWith }) => {
  it.each([33.33, 0.01, 66.67, 12.5, 0.5, 150, 0])(
    'accepts %s without a native validation error',
    (value) => {
      renderWith(value)
      const input = inputForLabel()
      expect(input.value).toBe(String(value))
      expect(input.validity.stepMismatch).toBe(false)
      expect(input.validity.valid).toBe(true)
    },
  )

  it('keeps the min 0 and max 150 bounds', () => {
    renderWith(33.33)
    const input = inputForLabel()
    expect(input.min).toBe('0')
    expect(input.max).toBe('150')
  })

  it.each([150.01, 200])('still rejects %s above the max', (value) => {
    renderWith(value)
    const input = inputForLabel()
    expect(input.validity.rangeOverflow).toBe(true)
    expect(input.validity.valid).toBe(false)
  })

  it('still rejects a negative value below the min', () => {
    renderWith(-1)
    const input = inputForLabel()
    expect(input.validity.rangeUnderflow).toBe(true)
    expect(input.validity.valid).toBe(false)
  })

  it('renders an empty input when no budget percentage is set', () => {
    renderWith(undefined)
    const input = inputForLabel()
    expect(input.value).toBe('')
    expect(input.validity.valid).toBe(true)
  })
})
