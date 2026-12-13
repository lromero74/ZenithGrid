import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import type { Account } from '../../contexts/AccountContext'
import type { ReportGoal, ReportSchedule } from '../../types'
import { CopyGoalModal } from './CopyGoalModal'

const TARGET: Account = {
  id: 3,
  name: 'Paper Trading',
  type: 'cex',
  is_default: false,
  is_active: true,
  is_paper_trading: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const LIVE_TARGET: Account = {
  id: 1,
  name: 'Coinbase (Primary)',
  type: 'cex',
  is_default: true,
  is_active: true,
  is_paper_trading: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const GOAL: ReportGoal = {
  id: 4,
  account_id: 1,
  name: 'Make Employment Optional',
  target_type: 'expenses',
  target_currency: 'USD',
  target_value: 4322.27,
  expense_period: 'monthly',
  time_horizon_months: 27,
  start_date: '2026-09-14T00:00:00',
  target_date: '2028-12-31T23:59:59',
  is_active: true,
  achieved_at: null,
  created_at: '2026-02-22T16:08:30',
}

const SCHEDULES: ReportSchedule[] = [
  {
    id: 5,
    name: 'Weekly Report',
    periodicity: 'Weekly (Monday)',
    schedule_type: 'weekly',
    schedule_days: null,
    quarter_start_month: null,
    period_window: 'full_prior',
    lookback_value: null,
    lookback_unit: null,
    force_standard_days: new Array<number>(),
    show_expense_lookahead: false,
    is_enabled: true,
    recipients: [],
    generate_ai_summary: false,
    goal_ids: [4],
    last_run_at: null,
    next_run_at: null,
    created_at: null,
  },
]

function renderModal(overrides: Partial<Parameters<typeof CopyGoalModal>[0]> = {}) {
  const onConfirm = vi.fn()
  const props: Parameters<typeof CopyGoalModal>[0] = {
    goal: GOAL,
    targetAccount: TARGET,
    targetAccounts: [TARGET],
    relatedSchedules: SCHEDULES,
    isSubmitting: false,
    onClose: vi.fn(),
    onSelectTarget: vi.fn(),
    onConfirm,
    ...overrides,
  }
  render(<CopyGoalModal {...props} />)
  return { onConfirm, props }
}

describe('CopyGoalModal copy/link mode', () => {
  test('defaults to Copy mode with independent submit label', () => {
    renderModal()
    expect(screen.getByRole('button', { name: /Copy Goal Only/i })).toBeInTheDocument()
    expect(
      screen.queryByText(/Changes apply only when you press Sync/i),
    ).not.toBeInTheDocument()
  })

  test('Link mode shows manual-sync explainer and Link submit label', () => {
    renderModal()
    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    expect(
      screen.getByText(/Linked\. Changes apply only when you press Sync/i),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/Edits sync across accounts/i),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Link Goal…' })).toBeInTheDocument()
  })

  test('copy confirm passes linkMode=false and empty linkScheduleIds', () => {
    const { onConfirm } = renderModal()
    fireEvent.click(screen.getByRole('checkbox', { name: /Weekly Report/i }))
    fireEvent.click(screen.getByRole('button', { name: /Copy Goal & 1 Schedule/i }))
    expect(onConfirm).toHaveBeenCalledWith(TARGET, [5], false, [], false)
  })

  test('link confirm passes linkMode=true with selected schedule ids', () => {
    const { onConfirm } = renderModal()
    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    fireEvent.click(screen.getByRole('checkbox', { name: /Weekly Report/i }))
    fireEvent.click(screen.getByRole('button', { name: /Link Goal & 1 Schedule/i }))
    expect(onConfirm).toHaveBeenCalledWith(TARGET, [5], true, [], false)
  })

  test('link-selected-schedules toggle forwards linkScheduleIds', () => {
    const { onConfirm } = renderModal()
    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    fireEvent.click(screen.getByRole('checkbox', { name: /Weekly Report/i }))
    fireEvent.click(screen.getByRole('checkbox', { name: /Link selected schedule too/i }))
    fireEvent.click(screen.getByRole('button', { name: /Link Goal & 1 Schedule/i }))
    expect(onConfirm).toHaveBeenCalledWith(TARGET, [5], true, [5], false)
  })

  test('link confirm without schedules passes empty arrays', () => {
    const { onConfirm } = renderModal({ relatedSchedules: [] })
    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Link Goal…' }))
    expect(onConfirm).toHaveBeenCalledWith(TARGET, [], true, [], false)
  })
})

describe('CopyGoalModal live-risk acknowledgement', () => {
  test('live target shows ack checkbox blocking link until ticked', () => {
    const { onConfirm } = renderModal({
      targetAccount: LIVE_TARGET,
      targetAccounts: [LIVE_TARGET],
    })
    fireEvent.click(screen.getByRole('button', { name: /Link \(manual sync\)/i }))
    const ack = screen.getByLabelText(/copies to a live account/i)
    expect(ack).toBeInTheDocument()
    const submit = screen.getByRole('button', { name: /Link Goal/i })
    expect(submit).toBeDisabled()
    fireEvent.click(ack)
    expect(submit).not.toBeDisabled()
    fireEvent.click(submit)
    expect(onConfirm).toHaveBeenCalledWith(LIVE_TARGET, [], true, [], true)
  })

  test('live target blocks copy until ack ticked', () => {
    const { onConfirm } = renderModal({
      targetAccount: LIVE_TARGET,
      targetAccounts: [LIVE_TARGET],
      relatedSchedules: [],
    })
    const ack = screen.getByLabelText(/copies to a live account/i)
    const submit = screen.getByRole('button', { name: /Copy Goal Only/i })
    expect(submit).toBeDisabled()
    fireEvent.click(ack)
    fireEvent.click(submit)
    expect(onConfirm).toHaveBeenCalledWith(LIVE_TARGET, [], false, [], true)
  })

  test('paper target needs no ack checkbox', () => {
    renderModal()
    expect(
      screen.queryByLabelText(/copies to a live account/i),
    ).not.toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /Copy Goal Only/i }),
    ).not.toBeDisabled()
  })
})

test('keeps controls reachable in a short landscape viewport', () => {
  renderModal()
  const dialog = screen.getByRole('dialog', { name: 'Copy Goal' })
  expect(dialog).toHaveClass('max-h-full', 'flex-col')
  expect(screen.getByRole('group', { name: 'Copy or link mode' }).parentElement)
    .toHaveClass('overflow-y-auto')
})
