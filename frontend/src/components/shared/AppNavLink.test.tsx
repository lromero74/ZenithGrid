import { describe, test, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AppNavLink } from './AppNavLink'

describe('AppNavLink', () => {
  test('exposes the page name when the visible label is hidden', () => {
    render(
      <MemoryRouter>
        <AppNavLink to="/news" label="News" className="nav-link">
          <span>icon</span>
        </AppNavLink>
      </MemoryRouter>,
    )

    const link = screen.getByRole('link', { name: 'News' })
    expect(link).toHaveAttribute('href', '/news')
    expect(link).toHaveAttribute('title', 'News')
    expect(link).toHaveAttribute('aria-label', 'News')
  })
})
