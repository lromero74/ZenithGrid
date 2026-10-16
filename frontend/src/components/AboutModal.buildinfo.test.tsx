import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { AboutModal } from './AboutModal'
import { BrandProvider } from '../contexts/BrandProvider'

function stubFetch(buildInfo: unknown, ok = true) {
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
      // BrandProvider's /api/brand call: fail it so defaults are used.
      return Promise.reject(new Error(`unexpected fetch: ${String(url)}`))
    }),
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('AboutModal frontend build stamp', () => {
  test('renders tag/sha/date line on build-info fetch success', async () => {
    stubFetch({ tag: 'v3.62.26', sha: 'abc1234', date: '2026-10-16T00:00:00.000Z', dirty: false })
    render(
      <BrandProvider>
        <AboutModal isOpen onClose={() => {}} />
      </BrandProvider>,
    )
    await waitFor(() => {
      expect(screen.getByText(/Frontend v3\.62\.26 \(abc1234, 2026-10-16\)/)).toBeInTheDocument()
    })
  })

  test('renders honest fallback on build-info fetch failure', async () => {
    stubFetch(null, false)
    render(
      <BrandProvider>
        <AboutModal isOpen onClose={() => {}} />
      </BrandProvider>,
    )
    await waitFor(() => {
      expect(screen.getByText('Frontend build info unavailable')).toBeInTheDocument()
    })
  })
})
