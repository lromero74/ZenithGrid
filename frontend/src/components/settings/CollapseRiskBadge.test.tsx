import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { CollapseRiskBadge } from './CollapseRiskBadge'

describe('CollapseRiskBadge', () => {
  it('renders nothing without a score', () => {
    const { container } = render(<CollapseRiskBadge />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows score, signals, and blocking note', () => {
    render(<CollapseRiskBadge risk={{ score: 5, signals: ['ath_drawdown', 'downtrend'], reasons: ['-85% from 90d high'], blocking: true }} />)
    const badge = screen.getByTestId('collapse-risk-badge')
    expect(badge).toHaveTextContent('Collapse risk 5')
    expect(badge.title).toContain('ath_drawdown, downtrend')
    expect(badge.title).toContain('no new deals')
    expect(badge.className).toContain('red')
  })

  it('is amber and non-blocking at watch level', () => {
    render(<CollapseRiskBadge risk={{ score: 3, signals: ['a'], reasons: [], blocking: false }} />)
    const badge = screen.getByTestId('collapse-risk-badge')
    expect(badge.className).toContain('amber')
    expect(badge.title).not.toContain('no new deals')
  })
})
