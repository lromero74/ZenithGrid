import {
  SOFT_BLOCK_PLOT_MARGIN_LEFT,
  SOFT_BLOCK_PLOT_MARGIN_RIGHT,
  handleLeftPx,
} from './softBlock'
import type { SoftBlockController } from './useSoftBlock'

// Soft-block toggle + N input. Sits beside the chart's other pills (Log
// scale) on the by-pair tab. N=0/off is first-class: no shade, no handle.
export function SoftBlockControls({ sb }: { sb: SoftBlockController }) {
  const nDisabled = !sb.effectiveEnabled
  return (
    <>
      <button
        type="button"
        onClick={() => sb.commitEnabled(!sb.effectiveEnabled)}
        aria-pressed={sb.effectiveEnabled}
        title="Soft-block the N worst 30d pairs on this account. New deals only — open deals unaffected."
        className={`px-3 py-1 rounded-full text-xs font-medium transition-colors ${
          sb.effectiveEnabled ? 'bg-blue-600 text-white' : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
        }`}
      >
        Soft-block
      </button>
      <label className={`flex items-center gap-1 text-xs ${nDisabled ? 'text-slate-500' : 'text-slate-400'}`}>
        N
        <input
          type="number"
          min={0}
          step={1}
          aria-label="Soft-block N"
          value={sb.nText ?? ''}
          disabled={nDisabled}
          aria-disabled={nDisabled}
          onFocus={() => sb.setNFocused(true)}
          onChange={(e) => sb.handleNChange(e.target.value)}
          onBlur={(e) => {
            sb.setNFocused(false)
            sb.commitN(e.target.value)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') (e.target as HTMLInputElement).blur()
          }}
          title={nDisabled
            ? 'N has no effect while soft-block is off — turn soft-block on to use it'
            : 'How many of the worst 30d pairs stop opening new deals (0 = off)'}
          className="w-16 rounded border border-slate-600 bg-slate-700 px-2 py-1 text-white font-mono text-xs disabled:cursor-not-allowed disabled:opacity-50"
        />
      </label>
      {nDisabled && (
        <span className="text-xs text-slate-500">
          N has no effect while soft-block is off
        </span>
      )}
      {sb.saveError && (
        <span role="alert" className="text-xs text-amber-300/90">
          Couldn&apos;t save soft-block setting — will retry
          <button
            type="button"
            onClick={sb.retrySave}
            className="ml-1 underline hover:text-amber-200"
          >
            Retry
          </button>
        </span>
      )}
    </>
  )
}

// Drag handle at the blocked-region boundary. Custom absolutely-positioned
// div: recharts 3.5.1 ReferenceArea/ReferenceLine are static, with no
// draggable primitive. Bar-count math is logScale-safe (boundaries, not px).
export function SoftBlockHandle({ sb, pairCount }: { sb: SoftBlockController; pairCount: number }) {
  if (!sb.effectiveEnabled || pairCount <= 0) return null
  const shownN = Math.min(sb.effectiveN, pairCount)
  // Measured plot geometry keeps frac in [0,1] inside the true plot area
  // (recharts YAxis widths sit on top of the BarChart margins). Falls back
  // to the margin-based position until measurable.
  const measuredLeft = sb.plotGeom ? handleLeftPx(sb.handleFrac, sb.plotGeom) : null
  return (
    <div
      ref={sb.handleRef}
      data-testid="soft-block-handle"
      role="slider"
      tabIndex={0}
      aria-label="Soft-block boundary"
      aria-valuemin={0}
      aria-valuemax={pairCount}
      aria-valuenow={shownN}
      title={sb.effectiveN > 0
        ? `Worst ${sb.effectiveN} of ${sb.softPairs.length} pairs soft-blocked (30d, this account). Drag to change N — new deals only, open deals unaffected.`
        : 'No pairs soft-blocked — drag left to hold back the worst losers. New deals only, open deals unaffected.'}
      onPointerDown={sb.onHandlePointerDown}
      onPointerMove={sb.onHandlePointerMove}
      onPointerUp={sb.endHandleDrag}
      onPointerCancel={sb.endHandleDrag}
      onKeyDown={sb.onHandleKeyDown}
      className="absolute top-0 bottom-0 w-0 cursor-ew-resize focus-visible:outline-2 focus-visible:outline-slate-300"
      style={{
        left: measuredLeft !== null
          ? `${measuredLeft}px`
          : `calc(${SOFT_BLOCK_PLOT_MARGIN_LEFT}px + ${sb.handleFrac} * (100% - ${SOFT_BLOCK_PLOT_MARGIN_LEFT + SOFT_BLOCK_PLOT_MARGIN_RIGHT}px))`,
        touchAction: 'none',
        transition: sb.dragging || sb.prefersReducedMotion ? 'none' : 'left 120ms ease-out',
      }}
    >
      {/* wide invisible hit zone */}
      <div className="absolute top-0 bottom-0 -left-3 w-6" />
      {/* divider line at the blocked-region boundary */}
      <div className="absolute top-0 bottom-0 -left-px w-0.5 bg-slate-400/70" />
      {/* grip tab */}
      <div className="absolute top-1 -left-3 flex w-6 justify-center">
        <div className="flex flex-col items-center gap-0.5 rounded-sm bg-slate-700 px-1.5 py-1 ring-1 ring-slate-500">
          <div className="h-px w-3 bg-slate-400" />
          <div className="h-px w-3 bg-slate-400" />
        </div>
      </div>
    </div>
  )
}
