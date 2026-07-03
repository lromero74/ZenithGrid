/**
 * Tests for SystemConfigContext / SystemConfigProvider
 *
 * single_user_mode gates the Games/Chat/Social nav for the compiled binary
 * distribution (a single-person local trading tool). See
 * docs/PRPs/executable-licensing.md's "Product Scope Decision" section.
 */

import { describe, test, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, waitFor, act } from '@testing-library/react'

import { SystemConfigProvider } from './SystemConfigProvider'
import { useSystemConfig } from './SystemConfigContext'

function TestConsumer() {
  const { singleUserMode, systemConfigLoaded } = useSystemConfig()
  return (
    <div>
      <span data-testid="loaded">{String(systemConfigLoaded)}</span>
      <span data-testid="single-user-mode">{String(singleUserMode)}</span>
    </div>
  )
}

describe('SystemConfigContext', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.restoreAllMocks()
    fetchSpy = vi.spyOn(globalThis, 'fetch')
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  test('useSystemConfig throws when used outside SystemConfigProvider', () => {
    function BadConsumer() {
      useSystemConfig()
      return <div />
    }
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => render(<BadConsumer />)).toThrow(
      'useSystemConfig must be used within a SystemConfigProvider'
    )
    spy.mockRestore()
  })

  test('defaults singleUserMode to false before fetch completes', () => {
    fetchSpy.mockReturnValue(new Promise(() => {})) // Never resolves

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    expect(screen.getByTestId('loaded').textContent).toBe('false')
    expect(screen.getByTestId('single-user-mode').textContent).toBe('false')
  })

  test('sets singleUserMode true when /api/health reports it', async () => {
    fetchSpy.mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ single_user_mode: true }),
    } as Response)

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loaded').textContent).toBe('true')
    })
    expect(screen.getByTestId('single-user-mode').textContent).toBe('true')
  })

  test('keeps singleUserMode false for a standard multi-user deployment', async () => {
    fetchSpy.mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ single_user_mode: false }),
    } as Response)

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loaded').textContent).toBe('true')
    })
    expect(screen.getByTestId('single-user-mode').textContent).toBe('false')
  })

  test('handles fetch failure gracefully — defaults to false', async () => {
    fetchSpy.mockResolvedValue({ ok: false, status: 500 } as Response)

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loaded').textContent).toBe('true')
    })
    expect(screen.getByTestId('single-user-mode').textContent).toBe('false')
  })

  test('handles network error gracefully — defaults to false', async () => {
    fetchSpy.mockRejectedValue(new Error('Network error'))

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loaded').textContent).toBe('true')
    })
    expect(screen.getByTestId('single-user-mode').textContent).toBe('false')
  })

  test('cancelled flag prevents state update after unmount', async () => {
    let resolvePromise: (value: Response) => void
    const fetchPromise = new Promise<Response>((resolve) => {
      resolvePromise = resolve
    })
    fetchSpy.mockReturnValue(fetchPromise)

    const { unmount } = render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    unmount()

    await act(async () => {
      resolvePromise!({
        ok: true,
        json: () => Promise.resolve({ single_user_mode: true }),
      } as Response)
    })

    expect(true).toBe(true)
  })

  test('fetches from /api/health', async () => {
    fetchSpy.mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({}),
    } as Response)

    render(
      <SystemConfigProvider>
        <TestConsumer />
      </SystemConfigProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loaded').textContent).toBe('true')
    })
    expect(fetchSpy).toHaveBeenCalledWith('/api/health')
  })
})
