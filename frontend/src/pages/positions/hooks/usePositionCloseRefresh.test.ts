import { renderHook } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import { usePositionCloseRefresh } from './usePositionCloseRefresh'

type Props = { list: { id: number }[] | undefined; acct: number }

describe('usePositionCloseRefresh', () => {
  const setup = (initial: Props) => {
    const onClosed = vi.fn()
    const hook = renderHook(
      ({ list, acct }: Props) => usePositionCloseRefresh(list, acct, onClosed),
      { initialProps: initial },
    )
    return { onClosed, ...hook }
  }

  test('fires when a previously open position disappears', () => {
    const { onClosed, rerender } = setup({ list: [{ id: 1 }, { id: 2 }], acct: 1 })
    expect(onClosed).not.toHaveBeenCalled()
    rerender({ list: [{ id: 2 }], acct: 1 })
    expect(onClosed).toHaveBeenCalledTimes(1)
  })

  test('does not fire on initial load, additions, or same list', () => {
    const { onClosed, rerender } = setup({ list: undefined, acct: 1 })
    rerender({ list: [{ id: 1 }], acct: 1 })
    rerender({ list: [{ id: 1 }, { id: 2 }], acct: 1 })
    rerender({ list: [{ id: 1 }, { id: 2 }], acct: 1 })
    expect(onClosed).not.toHaveBeenCalled()
  })

  test('does not fire when the account switches', () => {
    const { onClosed, rerender } = setup({ list: [{ id: 1 }], acct: 1 })
    rerender({ list: [{ id: 9 }], acct: 2 })
    expect(onClosed).not.toHaveBeenCalled()
  })
})
