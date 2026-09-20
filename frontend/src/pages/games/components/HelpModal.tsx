/**
 * Shared help/rules modal shell — overlay, scrollable panel, and close button.
 *
 * Single source of truth for the rules-modal chrome used by every game.
 * Game-specific rule content goes in `children`; this component owns only
 * the identical wrapper every game was pasting by hand.
 */

import type { ReactNode } from 'react'
import { X } from 'lucide-react'

interface HelpModalProps {
  onClose: () => void
  children: ReactNode
}

export function HelpModal({ onClose, children }: HelpModalProps) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70" onClick={onClose}>
      <div
        className="relative w-full max-w-lg max-h-[85vh] overflow-y-auto bg-slate-900 border border-slate-700 rounded-xl shadow-2xl p-5 sm:p-6"
        onClick={e => e.stopPropagation()}
      >
        <button onClick={onClose} className="absolute top-3 right-3 text-slate-400 hover:text-white" aria-label="Close rules">
          <X className="w-5 h-5" />
        </button>
        {children}
      </div>
    </div>
  )
}
