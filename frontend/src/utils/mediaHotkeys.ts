/** True when Space would type into a field instead of toggling media. */
export function isEditableHotkeyTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false
  const el = target as HTMLElement
  const tag = el.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (el.isContentEditable || el.getAttribute('contenteditable') === 'true') return true
  return Boolean(el.closest('input, textarea, select, [contenteditable="true"]'))
}

export function isMediaSpaceKey(event: { key: string; code: string }): boolean {
  return event.key === ' ' || event.code === 'Space'
}
