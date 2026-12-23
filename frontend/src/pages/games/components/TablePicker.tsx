/**
 * Per-game table selector: Classic (ZenithGrid-drawn UI, the default) or
 * the polished SharedGames table where one exists. Rooms always use
 * Classic until the room-intent seam lands, so the picker only affects
 * solo play.
 */

import type { TableChoice } from '../utils/polishedTables'

interface TablePickerProps {
  choice: TableChoice
  onChange: (choice: TableChoice) => void
}

export function TablePicker({ choice, onChange }: TablePickerProps) {
  return (
    <div
      className="flex rounded-lg overflow-hidden border border-slate-700 text-xs font-medium"
      role="group"
      aria-label="Table style"
    >
      {(['classic', 'polished'] as const).map((c) => (
        <button
          key={c}
          onClick={() => onChange(c)}
          aria-pressed={choice === c}
          className={`px-2 py-0.5 transition-colors ${
            choice === c
              ? 'bg-blue-600 text-white'
              : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
          }`}
        >
          {c === 'classic' ? 'Classic' : 'Polished'}
        </button>
      ))}
    </div>
  )
}
