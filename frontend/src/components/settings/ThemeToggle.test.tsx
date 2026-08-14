import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ThemeToggle } from './ThemeToggle'

describe('ThemeToggle', () => {
  test('stacks the theme row on a phone-width layout', () => {
    const { container } = render(<ThemeToggle theme="neon" onToggle={vi.fn()} />)
    expect(container.firstElementChild?.className).toContain('flex-col')
    expect(container.firstElementChild?.className).toContain('sm:flex-row')
    expect(screen.getByRole('button', { name: /theme/i }).className).toContain('self-start')
  })
})
