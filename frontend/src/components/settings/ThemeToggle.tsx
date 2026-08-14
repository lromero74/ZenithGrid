interface ThemeToggleProps {
  theme: string
  onToggle: () => void
}

/** Appearance switcher that stacks on phones so the long labels do not overflow. */
export function ThemeToggle({ theme, onToggle }: ThemeToggleProps) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p className="text-sm font-medium text-white">Theme</p>
        <p className="text-xs text-slate-400 mt-0.5">Switch between neon and classic color schemes</p>
      </div>
      <button
        type="button"
        onClick={onToggle}
        aria-label="Toggle theme"
        className="flex items-center self-start rounded-full bg-slate-700 p-1 border border-slate-600"
      >
        <span
          className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
            theme === 'neon' ? 'bg-cyan-600 text-white' : 'text-slate-400'
          }`}
        >
          <span className="sm:hidden">Neon</span>
          <span className="hidden sm:inline">Electric Blue Neon</span>
        </span>
        <span
          className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
            theme === 'classic' ? 'bg-blue-600 text-white' : 'text-slate-400'
          }`}
        >
          <span className="sm:hidden">Classic</span>
          <span className="hidden sm:inline">Classic Blue</span>
        </span>
      </button>
    </div>
  )
}
