import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom'
import DCABudgetConfigForm from './DCABudgetConfigForm'
import { botValidationApi } from '../../services/api'

vi.mock('../../services/api', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../../services/api')>()
  return {
    ...mod,
    botValidationApi: {
      ...mod.botValidationApi,
      getSoConditionPreview: vi.fn(),
    },
  }
})

const mockedPreview = vi.mocked(
  (botValidationApi as unknown as { getSoConditionPreview: ReturnType<typeof vi.fn> })
    .getSoConditionPreview,
)

function renderForm(
  onChange: (config: Record<string, unknown>) => void,
  config: Record<string, unknown> = {},
  effectiveMaxDeals = 18,
  extraProps: Record<string, unknown> = {},
) {
  return render(
    <DCABudgetConfigForm
      config={config}
      onChange={onChange}
      effectiveMaxDeals={effectiveMaxDeals}
      {...(extraProps as object)}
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

const GLOBAL_CONDITIONS = {
  groups: [
    {
      id: 'g1',
      logic: 'and',
      conditions: [
        { id: 'c1', type: 'rsi', operator: 'less_than', value: 30, timeframe: 'FIFTEEN_MINUTE', period: 14 },
      ],
    },
  ],
  groupLogic: 'and',
}

function soConfig(extra: Record<string, unknown> = {}) {
  return {
    max_safety_orders: 3,
    grace_safety_orders: 0,
    safety_order_conditions: GLOBAL_CONDITIONS,
    safety_order_logic: 'and',
    ...extra,
  }
}

function toggleCustom() {
  fireEvent.click(screen.getByLabelText(/customize per safety order/i))
}

describe('per-safety-order conditions (toggle-gated)', () => {
  beforeEach(() => {
    mockedPreview.mockReset()
    mockedPreview.mockRejectedValue(new Error('preview unavailable'))
  })

  it('OFF by default: checkbox present, no per-order rows, no editor keys written', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig())

    const box = screen.getByLabelText(/customize per safety order/i) as HTMLInputElement
    expect(box.checked).toBe(false)
    expect(screen.queryByText(/^SO1$/)).not.toBeInTheDocument()
    for (const call of onChange.mock.calls) {
      const saved = call[0] as Record<string, unknown>
      expect(saved).not.toHaveProperty('safety_order_overrides')
      expect(saved).not.toHaveProperty('so_custom_enabled')
      expect(saved).not.toHaveProperty('grace_budget_pct')
    }
  })

  it('ON reveals mode radio + collapsed SO rows (SO1 open)', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig())
    toggleCustom()

    expect(screen.getByLabelText(/escalate timeframes/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/custom conditions/i)).toBeInTheDocument()
    expect(screen.getByText(/^SO1$/)).toBeInTheDocument()
    expect(screen.getByText(/^SO2$/)).toBeInTheDocument()
    expect(screen.getByText(/^SO3$/)).toBeInTheDocument()
  })

  it('mode radio is exclusive', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig())
    toggleCustom()

    const escalate = screen.getByLabelText(/escalate timeframes/i) as HTMLInputElement
    const custom = screen.getByLabelText(/custom conditions/i) as HTMLInputElement
    expect(escalate.checked).toBe(true)
    expect(custom.checked).toBe(false)

    fireEvent.click(custom)
    expect(
      (screen.getByLabelText(/custom conditions/i) as HTMLInputElement).checked,
    ).toBe(true)
    expect(
      (screen.getByLabelText(/escalate timeframes/i) as HTMLInputElement).checked,
    ).toBe(false)
  })

  it('ON-then-OFF round-trips to the exact prior global config', () => {
    const onChange = vi.fn()
    const prior = soConfig()
    renderForm(onChange, prior)
    toggleCustom()
    toggleCustom()

    expect(onChange).toHaveBeenCalled()
    const saved = onChange.mock.calls.at(-1)[0] as Record<string, unknown>
    expect(saved).not.toHaveProperty('safety_order_overrides')
    expect(saved).not.toHaveProperty('so_custom_enabled')
    expect(saved.safety_order_conditions).toEqual(GLOBAL_CONDITIONS)
  })

  it('custom mode with empty groups warns the order will never fill', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig())
    toggleCustom()
    fireEvent.click(screen.getByLabelText(/custom conditions/i))

    // Remove the single seeded condition group from SO1
    const so1 = screen.getByText(/^SO1$/).closest('details') as HTMLElement
    const removeButtons = so1.querySelectorAll('button')
    const removeGroup = Array.from(removeButtons).find((b) =>
      /remove group/i.test(b.textContent || ''),
    )
    if (!removeGroup) throw new Error('remove group button not found in SO1')
    fireEvent.click(removeGroup)

    // Inline in the SO1 row AND in the section banner (save-blocked note).
    const hits = screen.getAllByText(/SO1 has no conditions — it will never fill/i)
    expect(hits.length).toBe(2)
    expect(hits.some((h) => so1.contains(h))).toBe(true)
  })

  it('escalated timeframe below global warns instead of erroring', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig())
    toggleCustom()

    // Step SO1 condition timeframe down from 15m to 5m via the stepper
    const so1 = screen.getByText(/^SO1$/).closest('details') as HTMLElement
    const stepDown = so1.querySelector('button[title="Step timeframe down"]')
    if (!stepDown) throw new Error('timeframe step-down button not found in SO1')
    fireEvent.click(stepDown)

    expect(screen.getByText(/below global/i)).toBeInTheDocument()
    expect(
      screen.queryByText(/has no conditions — it will never fill/i),
    ).not.toBeInTheDocument()
  })

  it('grace budget cap wording, inline reject of <=0, empty = unbounded', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig({ grace_safety_orders: 2 }))

    expect(
      screen.getByLabelText(/grace budget cap \(% of deal\)/i),
    ).toBeInTheDocument()
    expect(screen.getByText(/cap on extra grace spend/i)).toBeInTheDocument()
    expect(screen.queryByText(/reserved/i)).not.toBeInTheDocument()

    const cap = screen.getByLabelText(/grace budget cap \(% of deal\)/i) as HTMLInputElement
    fireEvent.change(cap, { target: { value: '-5' } })
    fireEvent.blur(cap)
    expect(screen.getByText(/must be greater than 0/i)).toBeInTheDocument()
    for (const call of onChange.mock.calls) {
      expect(call[0] as Record<string, unknown>).not.toHaveProperty(
        'grace_budget_pct',
      )
    }

    fireEvent.change(cap, { target: { value: '' } })
    fireEvent.blur(cap)
    const saved = onChange.mock.calls.at(-1)?.[0] as
      | Record<string, unknown>
      | undefined
    if (saved && 'grace_budget_pct' in saved) {
      expect(saved.grace_budget_pct).toBeNull()
    }
  })

  it('renders the backend-resolved preview per order, with per-fill diagnostics', async () => {
    mockedPreview.mockResolvedValue({
      orders: [
        { order_number: 1, source: 'global', summary: 'RSI < 30 on 15m', inherited: true, fills: [] },
        { order_number: 2, source: 'global', summary: 'RSI < 30 on 15m', inherited: true, fills: [] },
        {
          order_number: 3,
          source: 'custom',
          summary: 'RSI < 25 on 5m',
          inherited: false,
          fills: [{ label: 'SO3 fired on RSI-15m' }],
        },
      ],
    })
    const onChange = vi.fn()
    renderForm(onChange, soConfig())
    toggleCustom()

    await waitFor(() => {
      expect(screen.getByText(/SO3 fired on RSI-15m/i)).toBeInTheDocument()
    })
    expect(screen.getByText(/RSI < 25 on 5m/i)).toBeInTheDocument()
  })

  it('changing max_safety_orders appends a copy / truncates the tail only', () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <DCABudgetConfigForm
        config={soConfig({ max_safety_orders: 2 })}
        onChange={onChange}
        effectiveMaxDeals={18}
      />,
    )
    toggleCustom()
    expect(screen.getByText(/^SO2$/)).toBeInTheDocument()
    expect(screen.queryByText(/^SO3$/)).not.toBeInTheDocument()

    rerender(
      <DCABudgetConfigForm
        config={soConfig({ max_safety_orders: 3 })}
        onChange={onChange}
        effectiveMaxDeals={18}
      />,
    )
    expect(screen.getByText(/^SO3$/)).toBeInTheDocument()

    rerender(
      <DCABudgetConfigForm
        config={soConfig({ max_safety_orders: 1 })}
        onChange={onChange}
        effectiveMaxDeals={18}
      />,
    )
    expect(screen.getByText(/^SO1$/)).toBeInTheDocument()
    expect(screen.queryByText(/^SO2$/)).not.toBeInTheDocument()
  })

  it('grace orders show global fallback unless customized', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig({ max_safety_orders: 1, grace_safety_orders: 1 }))
    toggleCustom()

    const so2 = screen.getByText(/^SO2$/).closest('details') as HTMLElement
    expect(so2.textContent).toMatch(/grace -> global fallback/i)

    fireEvent.click(so2.querySelector('button') as HTMLButtonElement)
    expect(so2.textContent).not.toMatch(/grace -> global fallback/i)
  })

  it('maps server validate-config order codes to rows', () => {
    const onChange = vi.fn()
    renderForm(onChange, soConfig(), 18, {
      soServerWarnings: [
        { code: 'SO_TF_BELOW_GLOBAL', order_number: 2, message: 'server: TF below global' },
      ],
    })
    toggleCustom()

    const so2 = screen.getByText(/^SO2$/).closest('details') as HTMLElement
    expect(so2.textContent).toMatch(/server: TF below global/i)
    const so1 = screen.getByText(/^SO1$/).closest('details') as HTMLElement
    expect(so1.textContent).not.toMatch(/server: TF below global/i)
  })
})


describe('thin-book exit mode (slippage guard)', () => {
  it('is hidden until the slippage guard is on', () => {
    renderForm(vi.fn(), { slippage_guard: false })
    expect(screen.queryByLabelText('Thin-Book Exit')).toBeNull()
  })

  it('defaults to market chunks and hides ladder inputs', () => {
    renderForm(vi.fn(), { slippage_guard: true })
    const select = screen.getByLabelText('Thin-Book Exit') as HTMLSelectElement
    expect(select.value).toBe('market_chunks')
    expect(screen.queryByText('Ladder Steps')).toBeNull()
  })

  it('selecting limit ladder saves the mode', () => {
    const onChange = vi.fn()
    renderForm(onChange, { slippage_guard: true })
    fireEvent.change(screen.getByLabelText('Thin-Book Exit'), { target: { value: 'limit_ladder' } })
    const saved = onChange.mock.calls.at(-1)[0] as Record<string, unknown>
    expect(saved.thin_book_exit_mode).toBe('limit_ladder')
  })

  it('shows steps and step % inputs in ladder mode and saves integer steps', () => {
    const onChange = vi.fn()
    renderForm(onChange, { slippage_guard: true, thin_book_exit_mode: 'limit_ladder' })
    expect(screen.getByText('Ladder Step %')).toBeInTheDocument()
    const stepsInput = screen.getByText('Ladder Steps').closest('div')!.querySelector('input')!
    fireEvent.change(stepsInput, { target: { value: '4' } })
    const saved = onChange.mock.calls.at(-1)[0] as Record<string, unknown>
    expect(saved.thin_book_ladder_steps).toBe(4)
  })
})
