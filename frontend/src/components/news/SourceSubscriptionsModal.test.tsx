import { describe, test, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { SourceSubscriptionsModal } from './SourceSubscriptionsModal'

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(async () => ({
    ok: true,
    json: async () => ({
      sources: [],
      total: 0,
      custom_source_count: 0,
      max_custom_sources: 10,
    }),
  })),
}))

describe('SourceSubscriptionsModal', () => {
  test('names the close button and gives it a 44px target', async () => {
    render(<SourceSubscriptionsModal isOpen onClose={vi.fn()} />)

    const close = await waitFor(() => screen.getByRole('button', { name: 'Close sources' }))
    expect(close.className).toMatch(/min-h-11/)
    expect(close.className).toMatch(/min-w-11/)
  })
})
