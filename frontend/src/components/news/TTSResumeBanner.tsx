interface TTSResumeBannerProps {
  title: string
  positionLabel: string
  onResume: () => void
  onDismiss: () => void
}

export function TTSResumeBanner({
  title,
  positionLabel,
  onResume,
  onDismiss,
}: TTSResumeBannerProps) {
  return (
    <>
      <div className="fixed bottom-0 safe-bottom-banner left-0 right-0 z-50 bg-slate-800 border-t border-slate-700 shadow-2xl">
        <div className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center">
          <div className="min-w-0 flex-1">
            <p className="text-sm text-slate-300">Continue where you left off?</p>
            <p className="truncate text-xs text-slate-500">
              {title} ({positionLabel})
            </p>
          </div>
          <div className="flex w-full gap-2 sm:w-auto">
            <button
              type="button"
              onClick={onResume}
              className="min-h-11 flex-1 rounded-lg bg-green-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-green-500 sm:flex-none"
            >
              Resume
            </button>
            <button
              type="button"
              onClick={onDismiss}
              className="min-h-11 flex-1 rounded-lg bg-slate-700 px-4 py-2 text-sm font-medium text-slate-300 transition-colors hover:bg-slate-600 sm:flex-none"
            >
              Dismiss
            </button>
          </div>
        </div>
      </div>
      <div className="h-28 sm:h-16" />
    </>
  )
}
