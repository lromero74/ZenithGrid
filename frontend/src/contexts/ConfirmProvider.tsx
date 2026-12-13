/**
 * ConfirmProvider — renders the styled confirm dialog and supplies the
 * confirm() function via ConfirmContext. Replaces native window.confirm().
 *
 * The dialog is app-wide and modal, so it carries full dialog semantics:
 * role/aria-modal, an accessible name from the visible title, a named close
 * button, focus moved in on open and restored to the trigger on close, a
 * Tab/Shift+Tab focus trap, and Escape-to-cancel (same path as the Cancel
 * button, so resolution logic is untouched).
 */

import { useState, useCallback, useEffect, useRef, ReactNode } from 'react'
import { AlertTriangle } from 'lucide-react'
import { ConfirmContext, ConfirmOptions } from './ConfirmContext'
import { ModalClose } from '../components/shared/ModalClose'

interface ConfirmState {
  options: ConfirmOptions
  resolve: (value: boolean) => void
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<ConfirmState | null>(null)
  const dialogRef = useRef<HTMLDivElement | null>(null)
  const previouslyFocused = useRef<HTMLElement | null>(null)

  const confirm = useCallback((options: ConfirmOptions): Promise<boolean> => {
    return new Promise((resolve) => {
      setState({ options, resolve })
    })
  }, [])

  // Stable identities that read the live state via a functional update, so the
  // keydown effect doesn't have to re-subscribe on every open/close.
  const settle = useCallback((value: boolean) => {
    setState((current) => {
      current?.resolve(value)
      return null
    })
  }, [])

  const handleConfirm = useCallback(() => settle(true), [settle])

  const handleCancel = useCallback(() => settle(false), [settle])

  // Move focus into the dialog on open; restore it to whatever was focused
  // before on close/unmount so the page is left where the user left it.
  useEffect(() => {
    if (!state) return
    const dialog = dialogRef.current
    previouslyFocused.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    // Focus the dialog itself rather than the first button: the safe default
    // for a destructive confirmation is to make the user read the title first.
    dialog?.focus()

    return () => {
      const target = previouslyFocused.current
      previouslyFocused.current = null
      // isConnected guards against restoring into an already-detached node.
      if (target?.isConnected) target.focus()
    }
  }, [state])

  // Escape cancels (matching the Cancel button), and Tab is trapped while the
  // dialog is open. Listeners live only while the dialog is mounted, so focus
  // can never be trapped after it unmounts.
  useEffect(() => {
    if (!state) return

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        handleCancel()
        return
      }
      if (e.key !== 'Tab') return

      const dialog = dialogRef.current
      if (!dialog) return
      const items = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (el) => !el.hasAttribute('hidden') && el.getAttribute('aria-hidden') !== 'true'
      )
      const active = document.activeElement
      const inside = active instanceof HTMLElement && dialog.contains(active)

      if (items.length === 0 || !inside) {
        // Focus is on the dialog container itself or has escaped: pull it back.
        e.preventDefault()
        ;(e.shiftKey && items.length > 0 ? items[items.length - 1] : items[0] ?? dialog).focus()
        return
      }
      const first = items[0]
      const last = items[items.length - 1]
      if (e.shiftKey && active === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [state, handleCancel])

  const variant = state?.options.variant || 'default'
  const confirmLabel = state?.options.confirmLabel || 'Confirm'
  const cancelLabel = state?.options.cancelLabel || 'Cancel'

  const confirmBtnClass = variant === 'danger'
    ? 'bg-red-600 hover:bg-red-700'
    : variant === 'warning'
    ? 'bg-amber-600 hover:bg-amber-700'
    : 'bg-blue-600 hover:bg-blue-700'

  const titleColor = variant === 'danger'
    ? 'text-red-400'
    : variant === 'warning'
    ? 'text-amber-400'
    : 'text-white'

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {state && (
        <div className="fixed inset-0 modal-viewport bg-black/70 flex items-center justify-center z-[60] p-4">
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="confirm-dialog-title"
            tabIndex={-1}
            className="w-full max-w-md bg-slate-800 rounded-lg shadow-2xl border border-slate-700 outline-none"
          >
            {/* Header */}
            <div className="flex items-center justify-between p-4 border-b border-slate-700">
              <div className="flex items-center space-x-2">
                {variant !== 'default' && (
                  <AlertTriangle className={`w-5 h-5 ${variant === 'danger' ? 'text-red-400' : 'text-amber-400'}`} />
                )}
                <h3 id="confirm-dialog-title" className={`text-lg font-semibold ${titleColor}`}>
                  {state.options.title}
                </h3>
              </div>
              <ModalClose onClose={handleCancel} label={`Close ${state.options.title}`} />
            </div>

            {/* Body */}
            <div className="p-4">
              <p className="text-slate-300 text-sm whitespace-pre-line">{state.options.message}</p>
            </div>

            {/* Footer */}
            <div className="flex justify-end space-x-3 p-4 border-t border-slate-700">
              <button
                type="button"
                onClick={handleCancel}
                className="px-4 py-2 text-slate-300 hover:text-white hover:bg-slate-700 rounded-lg transition-colors"
              >
                {cancelLabel}
              </button>
              <button
                type="button"
                onClick={handleConfirm}
                className={`px-4 py-2 ${confirmBtnClass} text-white font-medium rounded-lg transition-colors`}
              >
                {confirmLabel}
              </button>
            </div>
          </div>
        </div>
      )}
    </ConfirmContext.Provider>
  )
}