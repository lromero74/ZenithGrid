import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import '@testing-library/jest-dom'
import { CoinCategorySelector } from './CoinCategorySelector'
import type { BotFormData } from '../../../components/bots'

function renderSelector(
  marketCategoryCounts: Record<string, number> | null,
  categoryCounts: Record<string, number> = { APPROVED: 122, BORDERLINE: 49 },
) {
  const formData = {
    strategy_config: { allowed_categories: ['APPROVED', 'BORDERLINE'] },
  } as BotFormData
  return render(
    <CoinCategorySelector
      formData={formData}
      setFormData={vi.fn()}
      coinCategoryData={{
        coinCategories: {},
        categoryCounts,
        overriddenCoins: new Set<string>(),
        marketCategoryCounts,
      }}
    />
  )
}

describe('CoinCategorySelector counts', () => {
  it('shows bare eligible count with market context', () => {
    renderSelector({ APPROVED: 12, BORDERLINE: 6 })

    expect(screen.getByText('(12)')).toBeInTheDocument()
    expect(screen.getByText('(6)')).toBeInTheDocument()
    expect(screen.queryByText(/\(\d+ of /)).not.toBeInTheDocument()
  })

  it('shows plain total when eligible equals total', () => {
    renderSelector({ APPROVED: 122 })

    expect(screen.getByText('(122)')).toBeInTheDocument()
    expect(screen.queryByText(/of 122/)).not.toBeInTheDocument()
  })

  it('keeps cards with zero eligible visible as (0)', () => {
    renderSelector({
      APPROVED: 12,
      BORDERLINE: 0,
      QUESTIONABLE: 0,
      MEME: 0,
      BLACKLISTED: 0,
      DELIST_RISK: 0,
    })

    expect(screen.getByText('Approved')).toBeInTheDocument()
    expect(screen.getByText('Borderline')).toBeInTheDocument()
    expect(screen.getAllByText('(0)')).toHaveLength(5)
  })

  it('shows plain totals without market context', () => {
    renderSelector(null)

    expect(screen.getByText('(122)')).toBeInTheDocument()
    expect(screen.getByText('(49)')).toBeInTheDocument()
  })
})
