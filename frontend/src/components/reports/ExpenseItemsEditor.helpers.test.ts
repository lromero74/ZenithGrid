import { describe, expect, it } from 'vitest'

import { isPercentOfIncomeCategory } from './ExpenseItemsEditor.helpers'

describe('isPercentOfIncomeCategory', () => {
  it('allows percent-of-income for Donations', () => {
    expect(isPercentOfIncomeCategory('Donations')).toBe(true)
  })

  it('allows percent-of-income for Buffer', () => {
    expect(isPercentOfIncomeCategory('Buffer')).toBe(true)
  })

  it('matches case-insensitively, including custom-typed categories', () => {
    expect(isPercentOfIncomeCategory('buffer')).toBe(true)
    expect(isPercentOfIncomeCategory('BUFFER')).toBe(true)
    expect(isPercentOfIncomeCategory('donations')).toBe(true)
  })

  it('rejects other categories', () => {
    expect(isPercentOfIncomeCategory('Housing')).toBe(false)
    expect(isPercentOfIncomeCategory('Other')).toBe(false)
    expect(isPercentOfIncomeCategory('')).toBe(false)
  })
})
