import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AddAccountModal } from './AddAccountModal'

vi.mock('../../contexts/AccountContext', () => ({
  useAccount: () => ({
    addAccount: vi.fn(),
    accounts: [],
  }),
  SUPPORTED_CHAINS: [{ id: 1, name: 'Ethereum' }],
}))

describe('AddAccountModal', () => {
  test('names the close button and gives it a 44px target', () => {
    render(<AddAccountModal isOpen onClose={vi.fn()} />)
    const close = screen.getByRole('button', { name: 'Close add account' })
    expect(close.className).toMatch(/min-h-11/)
    expect(close.className).toMatch(/min-w-11/)
  })
})
