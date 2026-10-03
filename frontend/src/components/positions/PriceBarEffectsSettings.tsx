/**
 * Settings rows for the advanced price-bar effects: master toggle (always
 * visible) and the tuning knobs (visible only while the toggle is on).
 * Every control writes through setPriceBarEffects, which clamps/whitelists.
 */
import {
  PIXEL_SIZES,
  setPriceBarEffects,
  usePriceBarEffects,
} from './priceBarEffects'
import type { PriceBarEffects } from './priceBarEffects'

type NumKey = 'heat' | 'flameHeight' | 'tipHeat' | 'speed' | 'iceLength' | 'fullFreezePct'
type BoolKey = 'drips' | 'snow' | 'cracks'

const SLIDERS: { key: NumKey; label: string; min: number; max: number; step: number }[] = [
  { key: 'heat', label: 'Heat', min: 0, max: 100, step: 1 },
  { key: 'flameHeight', label: 'Flame height', min: 1, max: 8, step: 1 },
  { key: 'tipHeat', label: 'Tip heat (0 = even)', min: 0, max: 100, step: 1 },
  { key: 'speed', label: 'Speed', min: 0.1, max: 2, step: 0.05 },
  { key: 'iceLength', label: 'Icicle length', min: 3, max: 10, step: 1 },
  { key: 'fullFreezePct', label: 'Full freeze at (% loss)', min: 2, max: 30, step: 1 },
]

const TOGGLES: { key: BoolKey; label: string }[] = [
  { key: 'drips', label: 'Drips' },
  { key: 'snow', label: 'Snow motes' },
  { key: 'cracks', label: 'Cracks when frozen' },
]

export function PriceBarEffectsSettings() {
  const fx: PriceBarEffects = usePriceBarEffects()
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
        <div className="mt-4 grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3" data-testid="price-bar-effect-knobs">
          {SLIDERS.map((s) => (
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
          ))}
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
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-400">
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
        </div>
      )}
    </div>
  )
}
