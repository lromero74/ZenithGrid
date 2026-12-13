import { afterEach, expect, test, vi } from 'vitest'
import { prepareLaunchViewport, viewportSummary } from './launchViewport'

const viewport = document.createElement('meta')
viewport.name = 'viewport'
const original = 'width=device-width, initial-scale=1.0, viewport-fit=cover'

afterEach(() => {
  viewport.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

test.each([
  [true, 932, 371, true],
  [true, 932, 430, false],
  [true, 430, 873, false],
  [false, 932, 371, false],
  [true, 932, 220, false],
] as const)('standalone %s at %dx%d needs a reset %s', (standalone, width, height, reset) => {
  vi.stubGlobal('innerWidth', width)
  vi.stubGlobal('innerHeight', height)
  vi.stubGlobal('screen', { width: 430, height: 932 })
  vi.stubGlobal('navigator', { standalone })
  viewport.content = original
  document.head.append(viewport)
  const change = vi.spyOn(viewport, 'content', 'set')
  const frame = vi.spyOn(window, 'requestAnimationFrame').mockReturnValue(1)
  prepareLaunchViewport()
  expect(change).toHaveBeenCalledTimes(reset ? 1 : 0)
  if (reset) {
    expect(viewport.content).toContain('viewport-fit=contain')
    frame.mock.calls[0][0](0)
    expect(viewport.content).toContain('viewport-fit=contain')
    frame.mock.calls[1][0](16)
  }
  expect(viewport.content).toBe(original)
})

test('missing viewport metadata does not prevent startup', () => {
  vi.stubGlobal('navigator', { standalone: true })
  vi.stubGlobal('innerWidth', 932)
  vi.stubGlobal('innerHeight', 371)
  vi.stubGlobal('screen', { width: 430, height: 932 })
  expect(prepareLaunchViewport).not.toThrow()
})

test('About preserves launch geometry after the visible area recovers', () => {
  vi.stubGlobal('navigator', { standalone: true })
  vi.stubGlobal('innerWidth', 932)
  vi.stubGlobal('innerHeight', 371)
  vi.stubGlobal('screen', { width: 430, height: 932 })
  viewport.content = original
  document.head.append(viewport)
  prepareLaunchViewport()
  vi.stubGlobal('innerHeight', 430)
  expect(viewportSummary()).toContain('launch 932×371 · layout retry · now 932×430')
})
