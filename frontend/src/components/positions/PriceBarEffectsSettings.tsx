/**
 * Settings rows for the advanced price-bar effects: master toggle (always
 * visible) and the tuning knobs (visible only while the toggle is on).
 * Every control writes through setPriceBarEffects, which clamps/whitelists.
 */
import type { ReactNode } from 'react'
import {
  DEFAULT_PRICE_BAR_EFFECTS,
  FIRE_MODES,
  FREEZE_MODES,
  PIXEL_SIZES,
  setPriceBarEffects,
  usePriceBarEffects,
} from './priceBarEffects'
import type { FireMode, FreezeMode, PriceBarEffects } from './priceBarEffects'

type NumKey = 'heat' | 'flameHeight' | 'tipHeat' | 'speed' | 'iceLength' | 'fullFreezePct'
type BoolKey = 'drips' | 'snow' | 'cracks'

const SLIDERS: { key: NumKey; label: string; min: number; max: number; step: number }[] = [
  { key: 'heat', label: 'Heat', min: 0, max: 100, step: 1 },
  { key: 'flameHeight', label: 'Flame height', min: 1, max: 8, step: 1 },
  { key: 'tipHeat', label: 'Tip heat (0 = even)', min: 0, max: 100, step: 1 },
  { key: 'speed', label: 'Speed', min: 0.1, max: 2, step: 0.05 },
  { key: 'iceLength', label: 'Icicle length', min: 3, max: 10, step: 1 },
]

const FREEZE_SLIDERS: Record<FreezeMode, { label: string; min: number; max: number; step: number }> = {
  percent: { label: 'Fully frozen at (% loss)', min: 2, max: 30, step: 1 },
  atr: { label: 'Fully frozen at (x ATR)', min: 0.5, max: 6, step: 0.5 },
}

const FIRE_SLIDERS: Record<FireMode, { label: string; min: number; max: number; step: number }> = {
  target: { label: 'Full fire at (x target)', min: 1.25, max: 5, step: 0.25 },
  atr: { label: 'Full fire at (x ATR above the bag price)', min: 0.5, max: 6, step: 0.5 },
}

const TOGGLES: { key: BoolKey; label: string }[] = [
  { key: 'drips', label: 'Drips' },
  { key: 'snow', label: 'Snow motes' },
  { key: 'cracks', label: 'Cracks when frozen' },
]

function FxGroup({ title, testId, children }: { title: string; testId: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={title} data-testid={testId} className="border-t border-slate-700 pt-3">
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-300 mb-2">{title}</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3">{children}</div>
    </div>
  )
}

function renderSlider(fx: PriceBarEffects, key: NumKey) {
  const s = SLIDERS.find((x) => x.key === key)!
  return (
    <label key={s.key} className="flex flex-col gap-1 text-xs text-slate-400">
      <span className="flex justify-between">
        {s.label}
        <output className="text-slate-200">{fx[s.key]}</output>
      </span>
      <input
        type="range"
        aria-label={s.label}
        min={s.min}
        max={s.max}
        step={s.step}
        value={fx[s.key]}
        onChange={(e) => setPriceBarEffects({ [s.key]: Number(e.target.value) })}
      />
    </label>
  )
}

export function PriceBarEffectsSettings() {
  const fx: PriceBarEffects = usePriceBarEffects()
  const freezeSlider = FREEZE_SLIDERS[fx.freezeMode]
  const freezeValue = fx.freezeMode === 'atr' ? fx.fullFreezeAtr : fx.fullFreezePct
  const fireSlider = FIRE_SLIDERS[fx.fireMode]
  const fireValue = fx.fireMode === 'atr' ? fx.fullFireAtr : fx.fullFireTarget

  const handleReset = () => {
    setPriceBarEffects({ ...DEFAULT_PRICE_BAR_EFFECTS, enabled: fx.enabled })
  }

  return (
    <div className="mt-6">
      <div className="flex items-center justify-between">
        <div className="pr-4">
          <p className="text-sm font-medium text-white">Advanced price-bar effects</p>
          <p className="text-xs text-slate-400 mt-0.5">
            Pixel fire on deals well above their minimum profit target, and ice on
            deals sinking toward their safety orders.
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={fx.enabled}
          aria-label="Advanced price-bar effects"
          onClick={() => setPriceBarEffects({ enabled: !fx.enabled })}
          className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors ${
            fx.enabled ? 'bg-green-600' : 'bg-slate-600'
          }`}
        >
          <span
            className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
              fx.enabled ? 'translate-x-6' : 'translate-x-1'
            }`}
          />
        </button>
      </div>

      {fx.enabled && (
        <div className="mt-4 space-y-4" data-testid="price-bar-effect-knobs">
          <div className="flex justify-end">
            <button
              type="button"
              onClick={handleReset}
              data-testid="reset-to-defaults-button"
              title="Restores the defaults; your on/off choice is kept"
              className="px-3 py-1 text-xs font-medium bg-slate-600 hover:bg-slate-500 text-slate-200 rounded transition-colors"
            >
              Reset effect settings
            </button>
          </div>
          <FxGroup title="General" testId="fx-group-general">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Pixel size
              <select
                aria-label="Pixel size"
                value={fx.pixelSize}
                onChange={(e) => setPriceBarEffects({ pixelSize: Number(e.target.value) as PriceBarEffects['pixelSize'] })}
                className="bg-slate-700 text-slate-200 rounded px-2 py-1"
              >
                {PIXEL_SIZES.map((p) => (
                  <option key={p} value={p}>{p} px</option>
                ))}
              </select>
            </label>
            {renderSlider(fx, 'speed')}
          </FxGroup>

          <FxGroup title="Fire (profit)" testId="fx-group-fire">
            {renderSlider(fx, 'heat')}
            {renderSlider(fx, 'flameHeight')}
            {renderSlider(fx, 'tipHeat')}
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Full fire scale
              <select
                aria-label="Full fire scale"
                value={fx.fireMode}
                onChange={(e) => setPriceBarEffects({ fireMode: e.target.value as FireMode })}
                className="bg-slate-700 text-slate-200 rounded px-2 py-1"
              >
                {FIRE_MODES.map((m) => (
                  <option key={m} value={m}>{m === 'target' ? 'Multiple of target' : 'ATR multiple'}</option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              <span className="flex justify-between">
                {fireSlider.label}
                <output className="text-slate-200">{fireValue}</output>
              </span>
              <input
                type="range"
                aria-label={fireSlider.label}
                min={fireSlider.min}
                max={fireSlider.max}
                step={fireSlider.step}
                value={fireValue}
                onChange={(e) =>
                  setPriceBarEffects(fx.fireMode === 'atr'
                    ? { fullFireAtr: Number(e.target.value) }
                    : { fullFireTarget: Number(e.target.value) })
                }
              />
            </label>
          </FxGroup>

          <FxGroup title="Ice (loss)" testId="fx-group-ice">
            {renderSlider(fx, 'iceLength')}
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Freeze scale
              <select
                aria-label="Freeze scale"
                value={fx.freezeMode}
                onChange={(e) => setPriceBarEffects({ freezeMode: e.target.value as FreezeMode })}
                className="bg-slate-700 text-slate-200 rounded px-2 py-1"
              >
                {FREEZE_MODES.map((m) => (
                  <option key={m} value={m}>{m === 'percent' ? 'Percent loss' : 'ATR multiple'}</option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              <span className="flex justify-between">
                {freezeSlider.label}
                <output className="text-slate-200">{freezeValue}</output>
              </span>
              <input
                type="range"
                aria-label={freezeSlider.label}
                min={freezeSlider.min}
                max={freezeSlider.max}
                step={freezeSlider.step}
                value={freezeValue}
                onChange={(e) =>
                  setPriceBarEffects(fx.freezeMode === 'atr'
                    ? { fullFreezeAtr: Number(e.target.value) }
                    : { fullFreezePct: Number(e.target.value) })
                }
              />
            </label>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-400 sm:col-span-2">
              {TOGGLES.map((t) => (
                <label key={t.key} className="inline-flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={fx[t.key]}
                    onChange={(e) => setPriceBarEffects({ [t.key]: e.target.checked })}
                  />
                  {t.label}
                </label>
              ))}
            </div>
          </FxGroup>
        </div>
      )}
    </div>
  )
}
