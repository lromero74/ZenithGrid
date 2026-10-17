import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { FrontendBuildLabel } from './FrontendBuildLabel'

function stubBuildInfoFetch(buildInfo: unknown, ok = true) {
  vi.stubGlobal(
    'fetch',
    vi.fn((url: unknown) => {
      if (typeof url === 'string' && url.includes('build-info.json')) {
        if (!ok) return Promise.reject(new Error('not found'))
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve(buildInfo),
        } as Response)
      }
      return Promise.reject(new Error(`unexpected fetch: ${String(url)}`))
    }),
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('FrontendBuildLabel (header frontend build stamp)', () => {
  test('renders the frontend build tag from build-info', async () => {
    stubBuildInfoFetch({ tag: 'v3.62.26', sha: 'abc1234', date: '2026-10-16T00:00:00.000Z', dirty: false })
    render(<FrontendBuildLabel />)
    await waitFor(() => {
      expect(screen.getByText(/UI v3\.62\.26 \(abc1234\)/)).toBeInTheDocument()
    })
  })

  test('renders an honest fallback when build-info is missing', async () => {
    stubBuildInfoFetch(null, false)
    render(<FrontendBuildLabel />)
    await waitFor(() => {
      expect(screen.getByText(/UI unknown/)).toBeInTheDocument()
    })
  })
})
