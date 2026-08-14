import { describe, test, expect } from 'vitest'
import { isEditableHotkeyTarget, isMediaSpaceKey } from './mediaHotkeys'

describe('isMediaSpaceKey', () => {
  test('matches Space', () => {
    expect(isMediaSpaceKey({ key: ' ', code: 'Space' })).toBe(true)
    expect(isMediaSpaceKey({ key: 'Escape', code: 'Escape' })).toBe(false)
  })
})

describe('isEditableHotkeyTarget', () => {
  test('ignores typing targets and allows the page', () => {
    const input = document.createElement('input')
    const textarea = document.createElement('textarea')
    const select = document.createElement('select')
    const editable = document.createElement('div')
    editable.setAttribute('contenteditable', 'true')
    const button = document.createElement('button')

    expect(isEditableHotkeyTarget(input)).toBe(true)
    expect(isEditableHotkeyTarget(textarea)).toBe(true)
    expect(isEditableHotkeyTarget(select)).toBe(true)
    expect(isEditableHotkeyTarget(editable)).toBe(true)
    expect(isEditableHotkeyTarget(button)).toBe(false)
    expect(isEditableHotkeyTarget(null)).toBe(false)
  })
})
