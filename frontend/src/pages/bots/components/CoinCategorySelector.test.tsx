import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import { CoinCategorySelector } from './CoinCategorySelector'
import type { BotFormData } from '../../../components/bots'

function renderSelector(
  marketCategoryCounts: Record<string, number> | null,
  categoryCounts: Record<string, number> = { APPROVED: 122, BORDERLINE: 49 },
  categoriesLoaded = true,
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
        categoriesLoaded,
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

  it('hides cards with zero eligible once loaded', () => {
    renderSelector({ APPROVED: 12, BORDERLINE: 0 })

    expect(screen.getByText('Approved')).toBeInTheDocument()
    expect(screen.getByText('(12)')).toBeInTheDocument()
    expect(screen.queryByText('Borderline')).not.toBeInTheDocument()
  })

  it('keeps zero-eligible cards visible until categories load', () => {
    // Before the fetch lands every pair defaults to APPROVED, so a
    // zero would mean "not loaded yet" — show totals, hide nothing.
    renderSelector(
      { APPROVED: 12, BORDERLINE: 0 },
      { APPROVED: 122, BORDERLINE: 49 },
      false,
    )

    expect(screen.getByText('Approved')).toBeInTheDocument()
    expect(screen.getByText('Borderline')).toBeInTheDocument()
    expect(screen.getByText('(122)')).toBeInTheDocument()
    expect(screen.getByText('(49)')).toBeInTheDocument()
  })

  it('shows plain totals without market context', () => {
    renderSelector(null)

    expect(screen.getByText('(122)')).toBeInTheDocument()
    expect(screen.getByText('(49)')).toBeInTheDocument()
  })
})

describe('CoinCategorySelector BLACKLISTED exclusion', () => {
  it('never renders a BLACKLISTED option, even with nonzero counts', () => {
    renderSelector(
      { APPROVED: 12, BORDERLINE: 6, BLACKLISTED: 3 },
      { APPROVED: 122, BORDERLINE: 49, BLACKLISTED: 5 },
    )

    expect(screen.queryByText('Blacklisted')).not.toBeInTheDocument()
    expect(screen.getByText('Approved')).toBeInTheDocument()
    expect(screen.getByText('Borderline')).toBeInTheDocument()
  })

  it('drops a legacy BLACKLISTED entry when toggling another category', () => {
    const setFormData = vi.fn()
    const formData = {
      strategy_config: { allowed_categories: ['APPROVED', 'BLACKLISTED'] },
    } as BotFormData
    render(
      <CoinCategorySelector
        formData={formData}
        setFormData={setFormData}
        coinCategoryData={{
          coinCategories: {},
          categoryCounts: { APPROVED: 122, BORDERLINE: 49 },
          overriddenCoins: new Set<string>(),
          categoriesLoaded: true,
          marketCategoryCounts: { APPROVED: 12, BORDERLINE: 6 },
        }}
      />
    )

    // Uncheck Approved: the write-back must not carry BLACKLISTED along.
    fireEvent.click(screen.getAllByRole('checkbox')[0])

    expect(setFormData).toHaveBeenCalledWith(
      expect.objectContaining({
        strategy_config: expect.objectContaining({
          allowed_categories: [],
        }),
      }),
    )
    const written = setFormData.mock.calls[0][0].strategy_config.allowed_categories as string[]
    expect(written).not.toContain('BLACKLISTED')
  })
})
