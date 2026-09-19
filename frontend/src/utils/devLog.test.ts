import { describe, test, expect, vi, afterEach } from 'vitest'
import { devLog } from './devLog'

describe('devLog', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
  })

  test('emits diagnostics in development', () => {
    vi.stubEnv('DEV', 'true')
    const spy = vi.spyOn(console, 'debug').mockImplementation(() => {})
    devLog('hello', 42)
    expect(spy).toHaveBeenCalledWith('hello', 42)
  })

  test('stays silent in production', () => {
    vi.stubEnv('DEV', '')
    const spy = vi.spyOn(console, 'debug').mockImplementation(() => {})
    devLog('hello', 42)
    expect(spy).not.toHaveBeenCalled()
  })
})
