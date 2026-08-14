import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { TTSResumeBanner } from './TTSResumeBanner'

describe('TTSResumeBanner', () => {
  test('stacks actions on a narrow phone layout', () => {
    const { container } = render(
      <TTSResumeBanner
        title="Fed holds rates"
        positionLabel="2/10"
        onResume={() => {}}
        onDismiss={() => {}}
      />,
    )
    const actionRow = screen.getByRole('button', { name: 'Resume' }).parentElement
    expect(actionRow?.className).toContain('w-full')
    expect(actionRow?.className).toContain('sm:w-auto')
    expect(container.firstElementChild?.querySelector('.flex-col')).toBeTruthy()
  })

  test('keeps tap targets tall enough for thumbs', () => {
    render(
      <TTSResumeBanner
        title="Fed holds rates"
        positionLabel="2/10"
        onResume={() => {}}
        onDismiss={() => {}}
      />,
    )
    expect(screen.getByRole('button', { name: 'Resume' }).className).toContain('min-h-11')
    expect(screen.getByRole('button', { name: 'Dismiss' }).className).toContain('min-h-11')
  })

  test('fires resume and dismiss', async () => {
    const user = userEvent.setup()
    const onResume = vi.fn()
    const onDismiss = vi.fn()
    render(
      <TTSResumeBanner
        title="Fed holds rates"
        positionLabel="2/10"
        onResume={onResume}
        onDismiss={onDismiss}
      />,
    )
    await user.click(screen.getByRole('button', { name: 'Resume' }))
    await user.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(onResume).toHaveBeenCalledTimes(1)
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })
})
