import { describe, expect, test, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { PairList } from './BotFormModalSections'
import { getDefaultFormData } from '../../../components/bots'
import type { TradingPair } from '../../../components/bots'
import type { SoftBlockSelectorData } from '../hooks/useBotForm'

const TRADING_PAIRS: TradingPair[] = [
  { value: 'GOOD-USD', label: 'GOOD-USD', group: 'USD', base: 'GOOD' },
  { value: 'BAD-USD', label: 'BAD-USD', group: 'USD', base: 'BAD' },
]

const coinCategoryData = {
  coinCategories: {},
  categoryCounts: {},
  overriddenCoins: new Set<string>(),
  categoriesLoaded: true,
  marketCategoryCounts: null,
}

const softBlockData: SoftBlockSelectorData = {
  enabled: true,
  n: 1,
  windowDays: 30,
  accountId: 1,
  rankedCount: 2,
  blockedByPair: {
    'BAD-USD': { rank: 1, pnlUsd: -42.5 },
  },
}

function renderList(handlePairToggle = vi.fn()) {
  return render(
    <PairList
      TRADING_PAIRS={TRADING_PAIRS}
      formData={{ ...getDefaultFormData(), product_ids: [] }}
      isMarketLocked={false}
      selectedMarket="USD"
      handlePairToggle={handlePairToggle}
      coinCategoryData={coinCategoryData}
      softBlockData={softBlockData}
    />,
  )
}

describe('PairList soft-block advisory shade', () => {
  test('blocked pair shows shade and reason yet remains selectable', () => {
    const onToggle = vi.fn()
    renderList(onToggle)

    const label = screen.getByText('BAD-USD').closest('label') as HTMLLabelElement
    expect(label.className).toMatch(/bg-red-500\/10/)
    expect(label.title).toMatch(/#1 of 2/)
    expect(label.title).toMatch(/-\$42\.50/)
    expect(label.title).toMatch(/new deals only/i)
    expect(label.title.toLowerCase()).not.toMatch(/banned|cannot be traded/)

    const box = screen.getByText('BAD-USD').closest('label')?.querySelector('input') as HTMLInputElement
    expect(box.disabled).toBe(false)
    fireEvent.click(box)
    expect(onToggle).toHaveBeenCalledWith('BAD-USD', true)
  })

  test('unblocked pair has no shade or reason', () => {
    renderList()
    const label = screen.getByText('GOOD-USD').closest('label') as HTMLLabelElement
    expect(label.className).not.toMatch(/bg-red-500\/10/)
    expect(label.title).toBe('')
  })

  test('disabled soft-block shows no shade', () => {
    render(
      <PairList
        TRADING_PAIRS={TRADING_PAIRS}
        formData={{ ...getDefaultFormData(), product_ids: [] }}
        isMarketLocked={false}
        selectedMarket="USD"
        handlePairToggle={vi.fn()}
        coinCategoryData={coinCategoryData}
        softBlockData={{ ...softBlockData, enabled: false, blockedByPair: {} }}
      />,
    )
    const label = screen.getByText('BAD-USD').closest('label') as HTMLLabelElement
    expect(label.className).not.toMatch(/bg-red-500\/10/)
  })
})
