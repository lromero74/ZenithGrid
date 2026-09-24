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

/** Titled rules section. Shared by every game's help content. */
export function Sec({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mb-4">
      <h3 className="text-sm font-semibold text-slate-200 mb-1">{title}</h3>
      <div className="text-xs leading-relaxed text-slate-400">{children}</div>
    </div>
  )
}

/** Bulleted rules line (render inside a `<ul>`). */
export function Li({ children }: { children: ReactNode }) {
  return <li className="flex gap-1.5 text-xs"><span className="text-slate-600 mt-0.5">&bull;</span><span>{children}</span></li>
}

/** Emphasized term; `className` overrides the default white text color. */
export function B({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={`${className ?? 'text-white'} font-medium`}>{children}</span>
}
