import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import type { ExpenseItem } from '../../types'
import { ExpenseRowDisplay } from './SortableExpenseRow'

// M6: ONE presentational row for expense items. The read-only path in
// ExpenseItemsEditor used to re-implement this rendering inline and
// had drifted — it lacked the blocked branch and the
// monthly-contribution line the editable row shows. These tests pin
// the shared display contract both paths now render.

const BASE: ExpenseItem = {
  id: 1,
  goal_id: 1,
  category: 'Housing',
  name: 'Rent',
  amount: 1200,
  frequency: 'monthly',
  is_active: true,
  normalized_amount: 1200,
  created_at: null,
}

function renderRow(item: ExpenseItem) {
  return render(
    <ExpenseRowDisplay item={item} index={0} total={3} prefix="$" periodLabel="/mo" />,
  )
}

describe('ExpenseRowDisplay', () => {
  test('expense row shows amount and normalized amount', () => {
    renderRow(BASE)
    expect(screen.getByText('Rent')).toBeInTheDocument()
    expect(screen.getByText('#1/3')).toBeInTheDocument()
    // Amount (with frequency label) and normalized amount both render.
    expect(screen.getAllByText('$1,200/mo').length).toBeGreaterThan(0)
  })

  test('blocked savings target shows the Blocked framing', () => {
    renderRow({
      ...BASE,
      item_type: 'savings_target',
      name: 'House deposit',
      savings_target_amount: 5000,
      savings_target_date: '2027-06-01',
      waterfall_status: 'blocked',
      capital_required: 4200,
    })
    expect(screen.getByText(/Blocked — need \$4,200/)).toBeInTheDocument()
  })

  test('savings gap shows the monthly-contribution alternative', () => {
    renderRow({
      ...BASE,
      item_type: 'savings_target',
      name: 'Emergency fund',
      savings_target_amount: 9000,
      savings_target_date: '2027-01-01',
      capital_required: 8000,
      capital_gap: 3000,
      dynamic_reserved: 5000,
      monthly_contribution: 250,
    })
    expect(screen.getByText(/gap: \$3,000/)).toBeInTheDocument()
    expect(screen.getByText(/or \$250\/mo from income/)).toBeInTheDocument()
  })

  test('funded savings target shows Reserved', () => {
    renderRow({
      ...BASE,
      item_type: 'savings_target',
      name: 'Trip',
      savings_target_amount: 2000,
      savings_target_date: '2027-03-01',
      capital_required: 1800,
      capital_gap: 0,
      dynamic_reserved: 1800,
    })
    expect(screen.getByText(/Reserved: \$1,800/)).toBeInTheDocument()
  })
})
