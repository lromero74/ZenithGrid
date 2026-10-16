import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, test, vi } from 'vitest'

vi.mock('../../services/api', () => ({
  authFetch: vi.fn(),
}))

import { authFetch } from '../../services/api'
import { SoftBlockControls } from './SoftBlockOverlay'
import { useSoftBlock } from './useSoftBlock'

const mockedFetch = vi.mocked(authFetch)
const SAVE_NOTE = "Couldn't save soft-block setting"

function serverState() {
  return {
    account_id: 1, enabled: false, n: 0, window_days: 30, pairs: [],
  }
}

function Harness() {
  const sb = useSoftBlock(1, 4)
  return (
    <>
      <SoftBlockControls sb={sb} />
    </>
  )
}

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><Harness /></QueryClientProvider>)
  return client
}

describe('useSoftBlock persistence failure (failed PUT)', () => {
  test('failed PUT keeps the draft applied and shows an honest note', async () => {
    mockedFetch.mockImplementation(async (_url: unknown, opts?: unknown) => {
      if ((opts as RequestInit | undefined)?.method === 'PUT') {
        throw new Error('network down')
      }
      return { ok: true, json: async () => serverState() } as unknown as Response
    })
    setup()
    fireEvent.click(screen.getByRole('button', { name: 'Soft-block' }))

    await waitFor(() => {
      expect(screen.getByText(SAVE_NOTE, { exact: false })).toBeTruthy()
    })
    // Draft is kept, not silently reverted: the toggle still shows on.
    expect(screen.getByRole('button', { name: 'Soft-block' }).getAttribute('aria-pressed')).toBe('true')
  })

  test('successful PUT clears the draft and shows no note', async () => {
    mockedFetch.mockImplementation(async (_url: unknown, opts?: unknown) => {
      if ((opts as RequestInit | undefined)?.method === 'PUT') {
        return { ok: true, json: async () => ({ enabled: true, n: 0 }) } as unknown as Response
      }
      return { ok: true, json: async () => serverState() } as unknown as Response
    })
    setup()
    fireEvent.click(screen.getByRole('button', { name: 'Soft-block' }))

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Soft-block' }).getAttribute('aria-pressed')).toBe('true')
    })
    expect(screen.queryByText(SAVE_NOTE, { exact: false })).toBeNull()
  })
})
