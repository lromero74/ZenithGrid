import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ModalClose } from './ModalClose'

describe('ModalClose', () => {
  test('uses a named 44px target and fires onClose', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    render(<ModalClose onClose={onClose} label="Close about" />)

    const button = screen.getByRole('button', { name: 'Close about' })
    expect(button.className).toMatch(/min-h-11/)
    expect(button.className).toMatch(/min-w-11/)
    await user.click(button)
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
