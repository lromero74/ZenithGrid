import { useEffect, useState } from 'react';

// Backend cap for drift_threshold_pct (accounts.py: le=10). The single slider must not exceed it.
export const SINGLE_SLIDER_MAX = 10;
// Split (sell/buy) sliders: wider, because drift_over_pct / drift_under_pct accept 0..100.
export const DRIFT_SLIDER_MAX = 25;

export interface DriftLimitsPatch {
  drift_over_pct?: number;
  drift_under_pct?: number;
  clear_drift_over_pct?: boolean;
  clear_drift_under_pct?: boolean;
}

// Parse a typed value: must be a finite number 0..100. Empty is not allowed in split mode.
function parseLimit(raw: string): number | null {
  const text = raw.trim();
  if (text === '') return null;
  const value = Number(text);
  if (!Number.isFinite(value) || value < 0 || value > 100) return null;
  return value;
}

function SplitLimit({
  label, field, value, disabled, onChange,
}: {
  label: string;
  field: 'over' | 'under';
  value: number;
  disabled: boolean;
  onChange: (patch: DriftLimitsPatch) => void;
}) {
  const [draft, setDraft] = useState(String(value));
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(String(value));
    setError(null);
  }, [value]);

  const send = (n: number) => onChange(field === 'over' ? { drift_over_pct: n } : { drift_under_pct: n });

  const handleNumber = (raw: string) => {
    setDraft(raw);
    const parsed = parseLimit(raw);
    if (parsed === null) {
      setError('Enter a number between 0 and 100.');
      return;
    }
    setError(null);
    send(parsed);
  };

  return (
    <div className="space-y-1">
      <label className="block text-sm font-medium text-slate-300">
        {label}
        <input
          type="range"
          min={1}
          max={DRIFT_SLIDER_MAX}
          step={1}
          value={Math.min(value, DRIFT_SLIDER_MAX)}
          disabled={disabled}
          onChange={(e) => send(parseInt(e.target.value, 10))}
          className="w-full"
        />
      </label>
      <input
        type="number"
        min={0}
        max={100}
        step={0.5}
        inputMode="decimal"
        aria-label={`${field === 'over' ? 'Sell when over' : 'Buy when under'} value (%)`}
        value={draft}
        disabled={disabled}
        onChange={(e) => handleNumber(e.target.value)}
        aria-invalid={error ? true : undefined}
        className="w-24 bg-slate-700 text-white px-2 py-1 rounded border border-slate-600 text-sm"
      />
      {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
    </div>
  );
}

interface DriftControlsProps {
  threshold: number;
  over: number | null;
  under: number | null;
  disabled: boolean;
  onThresholdChange: (threshold: number) => void;
  onPatch: (patch: DriftLimitsPatch) => void;
  onClear: () => void;
}

// Single mode (default): one slider bound to drift_threshold_pct. Split mode: explicit sell and buy
// limits, both always set (no empty state). Stored overrides start the control in split mode.
export function DriftControls({
  threshold, over, under, disabled, onThresholdChange, onPatch, onClear,
}: DriftControlsProps) {
  const [split, setSplit] = useState(over !== null || under !== null);

  const enterSplit = () => {
    setSplit(true);
    onPatch({ drift_over_pct: threshold, drift_under_pct: threshold });
  };

  const collapse = () => {
    setSplit(false);
    onClear();
  };

  if (!split) {
    return (
      <div className="space-y-2">
        <label className="block text-sm font-medium text-slate-300">
          Rebalance when off target by {threshold}%
          <input
            type="range"
            min={1}
            max={SINGLE_SLIDER_MAX}
            step={1}
            value={Math.min(threshold, SINGLE_SLIDER_MAX)}
            disabled={disabled}
            aria-label="Rebalance when off target by"
            onChange={(e) => onThresholdChange(parseInt(e.target.value, 10))}
            className="w-full"
          />
        </label>
        <button type="button" onClick={enterSplit} disabled={disabled} className="text-xs text-slate-300 underline">
          Set sell and buy separately
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <SplitLimit
        label="Sell when over target by"
        field="over"
        value={over ?? threshold}
        disabled={disabled}
        onChange={onPatch}
      />
      <SplitLimit
        label="Buy when under target by"
        field="under"
        value={under ?? threshold}
        disabled={disabled}
        onChange={onPatch}
      />
      <button type="button" onClick={collapse} disabled={disabled} className="text-xs text-slate-300 underline">
        Use one value for both
      </button>
    </div>
  );
}
