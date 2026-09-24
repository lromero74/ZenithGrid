/**
 * Shown in place of the mini-player until functional cookies are allowed:
 * the YouTube embed sets its own cookies, so nothing loads from YouTube
 * before the visitor opts in (same gate as the TradingView charts).
 */
import { X } from 'lucide-react'
import { useCookieConsent } from '../privacy/CookieConsentContext'

export function YouTubeConsentBar({ title, onClose }: { title: string; onClose: () => void }) {
  const { allowFunctionalOnce, saveChoices, setPreferencesOpen } = useCookieConsent()

  return (
    <div
      role="region"
      aria-label="Video consent"
      className="fixed z-50 bottom-0 left-0 right-0 bg-slate-800 border-t border-slate-700 shadow-2xl px-4 py-3"
    >
      <div className="max-w-6xl mx-auto flex flex-col sm:flex-row sm:items-center gap-3">
        <div className="flex-1 min-w-0">
          <p className="text-sm text-white truncate">{title}</p>
          <p className="text-xs text-slate-400">
            This video plays from YouTube, and YouTube sets its own cookies on
            your device. Nothing loads until you allow it.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={allowFunctionalOnce}
            className="px-3 py-1.5 rounded bg-slate-700 text-slate-200 hover:bg-slate-600 text-xs"
          >
            Play once
          </button>
          <button
            type="button"
            onClick={() => saveChoices({ functional: true })}
            className="px-3 py-1.5 rounded bg-blue-600 text-white hover:bg-blue-500 text-xs font-medium"
          >
            Always allow
          </button>
          <button
            type="button"
            onClick={() => setPreferencesOpen(true)}
            className="px-3 py-1.5 rounded text-slate-400 hover:text-white text-xs"
          >
            Cookie settings
          </button>
          <button
            type="button"
            onClick={onClose}
            title="Close player"
            aria-label="Close player"
            className="p-1.5 rounded text-slate-400 hover:text-white hover:bg-slate-700"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>
    </div>
  )
}
