import { X } from 'lucide-react'

interface ModalCloseProps {
  onClose: () => void
  label?: string
}

/** Named 44px header close used by app modals. */
export function ModalClose({ onClose, label = 'Close' }: ModalCloseProps) {
  return (
    <button
      type="button"
      onClick={onClose}
      aria-label={label}
      className="flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-lg text-slate-400 transition-colors hover:bg-slate-700 hover:text-white"
    >
      <X className="w-5 h-5" />
    </button>
  )
}
