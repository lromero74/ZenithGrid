import { useState } from 'react'
import { Wrench } from 'lucide-react'
import { useMaintenanceWindow } from '../hooks/useMaintenanceWindow'

const DISMISSED_EPISODE_KEY = 'coinbase-maintenance-dismissed-episode'

/**
 * Exchange-wide Coinbase maintenance surfacing: a calm runner under the
 * header for the whole window, plus a modal shown once per episode. The
 * dismissal is keyed to the episode's backend-reported start, so the same
 * episode never re-nags (even across refetches) and the next distinct
 * window shows the modal again.
 */
export function MaintenanceNotice() {
  const { active, startedAt } = useMaintenanceWindow()
  const [dismissedEpisode, setDismissedEpisode] = useState<string | null>(
    () => localStorage.getItem(DISMISSED_EPISODE_KEY),
  )

  if (!active) return null

  const showModal = startedAt !== null && dismissedEpisode !== startedAt
  const acknowledge = () => {
    if (startedAt) {
      localStorage.setItem(DISMISSED_EPISODE_KEY, startedAt)
      setDismissedEpisode(startedAt)
    }
  }

  return (
    <>
      <div className="bg-sky-900/50 border-b border-sky-600/50">
        <div className="container mx-auto px-4 sm:px-6 py-2">
          <div className="flex items-center justify-center space-x-2 text-sky-200">
            <Wrench className="w-5 h-5" />
            <span className="text-sm font-medium">
              Coinbase Maintenance - Trading is temporarily paused, positions are unaffected
            </span>
            <Wrench className="w-5 h-5" />
          </div>
        </div>
      </div>
      {showModal && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4">
          <div
            className="bg-slate-800 border border-sky-600/50 rounded-lg max-w-md w-full max-h-[90vh] overflow-y-auto p-6 shadow-xl"
            role="dialog"
            aria-modal="true"
            aria-label="Coinbase maintenance"
          >
            <div className="flex items-center space-x-2 text-sky-200">
              <Wrench className="w-5 h-5" />
              <h2 className="text-lg font-semibold">Coinbase is under maintenance</h2>
            </div>
            <p className="mt-3 text-sm text-slate-300">
              Coinbase has temporarily paused trading while it performs maintenance.
              Your positions are unaffected, and trading should resume when the
              maintenance window ends. Order actions are disabled until then.
            </p>
            <button
              className="mt-5 w-full px-4 py-2 rounded bg-sky-600 hover:bg-sky-500 text-white text-sm font-medium transition-colors"
              onClick={acknowledge}
            >
              Got it
            </button>
          </div>
        </div>
      )}
    </>
  )
}
