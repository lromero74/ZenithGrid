import { describe, test, expect, vi, beforeEach } from 'vitest'
import { render, waitFor, cleanup } from '@testing-library/react'
import { PolishedWarTable } from './PolishedWarTable'

const mountGame = vi.fn()
const dispose = vi.fn()

vi.mock('shared-games/mount', () => ({
  mountGame: (...args: unknown[]) => mountGame(...args),
}))

beforeEach(() => {
  cleanup()
  mountGame.mockReset()
  dispose.mockReset()
  mountGame.mockResolvedValue({ dispose })
})

describe('PolishedWarTable', () => {
  test('mounts the polished war table with the ZenithGrid app id', async () => {
    const onGameOver = vi.fn()
    render(<PolishedWarTable onGameOver={onGameOver} />)
    await waitFor(() => expect(mountGame).toHaveBeenCalledTimes(1))
    const [el, opts] = mountGame.mock.calls[0] as [HTMLElement, Record<string, unknown>]
    expect(el.tagName).toBe('DIV')
    expect(opts.gameId).toBe('war')
    expect(opts.appId).toBe('zenithgrid')
  })

  test('forwards the embedded game-over result to the host', async () => {
    const onGameOver = vi.fn()
    render(<PolishedWarTable onGameOver={onGameOver} />)
    await waitFor(() => expect(mountGame).toHaveBeenCalledTimes(1))
    const [, opts] = mountGame.mock.calls[0] as [HTMLElement, Record<string, (m: unknown) => void>]
    const match = { gameId: 'war', seats: [] }
    opts.onGameOver(match)
    expect(onGameOver).toHaveBeenCalledWith(match)
  })

  test('unmounting while the mount is in flight disposes the late handle', async () => {
    let resolveMount!: (handle: { dispose: () => void }) => void
    mountGame.mockImplementationOnce(
      () => new Promise((resolve) => { resolveMount = resolve }),
    )
    const { container, unmount } = render(<PolishedWarTable />)
    await waitFor(() => expect(mountGame).toHaveBeenCalledTimes(1))
    const mountEl = container.querySelector('[data-testid="polished-war-table"]') as HTMLElement
    mountEl.innerHTML = '<div class="sg-table">stale</div>'
    unmount()
    const lateDispose = vi.fn()
    resolveMount({ dispose: lateDispose })
    await waitFor(() => expect(lateDispose).toHaveBeenCalledTimes(1))
    expect(mountEl.innerHTML).toBe('')
  })

  test('a mount failure falls back via onMountError', async () => {
    const onMountError = vi.fn()
    mountGame.mockRejectedValueOnce(new Error('no network'))
    render(<PolishedWarTable onMountError={onMountError} />)
    await waitFor(() => expect(onMountError).toHaveBeenCalledTimes(1))
  })

  test('disposes the embed and the table leaves the document on unmount', async () => {
    const { container, unmount } = render(<PolishedWarTable />)
    await waitFor(() => expect(mountGame).toHaveBeenCalledTimes(1))
    const mountEl = container.querySelector('[data-testid="polished-war-table"]') as HTMLElement
    mountEl.innerHTML = '<div class="sg-table">stale</div>'
    unmount()
    expect(dispose).toHaveBeenCalledTimes(1)
    expect(container.querySelector('.sg-table')).toBeNull()
  })
})
