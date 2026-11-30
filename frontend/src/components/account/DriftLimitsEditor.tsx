import { useEffect, useState } from 'react';

export interface DriftLimitsPatch {
  drift_over_pct?: number;
  drift_under_pct?: number;
  clear_drift_over_pct?: boolean;
  clear_drift_under_pct?: boolean;
}

interface DriftLimitsEditorProps {
  over: number | null;
  under: number | null;
  threshold: number;
  disabled: boolean;
  onChange: (patch: DriftLimitsPatch) => void;
  onClear: () => void;
}

// Parse a typed value: '' means "use the threshold"; anything else must be a finite number 0..100.
function parseLimit(raw: string): { kind: 'clear' } | { kind: 'value'; value: number } | { kind: 'invalid' } {
  const text = raw.trim();
  if (text === '') return { kind: 'clear' };
  const value = Number(text);
  if (!Number.isFinite(value) || value < 0 || value > 100) return { kind: 'invalid' };
  return { kind: 'value', value };
}

function LimitField({
  id, label, prop, threshold, disabled, field, onChange,
}: {
  id: string;
  label: string;
  prop: number | null;
  threshold: number;
  disabled: boolean;
  field: 'over' | 'under';
  onChange: (patch: DriftLimitsPatch) => void;
}) {
  const [draft, setDraft] = useState(prop === null ? '' : String(prop));
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(prop === null ? '' : String(prop));
    setError(null);
  }, [prop]);

  const handleChange = (raw: string) => {
    setDraft(raw);
    const parsed = parseLimit(raw);
    if (parsed.kind === 'invalid') {
      setError('Enter a number between 0 and 100.');
      return;
    }
    setError(null);
    if (parsed.kind === 'clear') {
      onChange(field === 'over' ? { clear_drift_over_pct: true } : { clear_drift_under_pct: true });
    } else {
      onChange(field === 'over' ? { drift_over_pct: parsed.value } : { drift_under_pct: parsed.value });
    }
  };

  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-slate-300 mb-1">{label}</label>
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="number"
          min={0}
          max={100}
          step={0.5}
          inputMode="decimal"
          value={draft}
          placeholder={`same as threshold (${threshold}%)`}
          onChange={(e) => handleChange(e.target.value)}
          disabled={disabled}
          aria-invalid={error ? true : undefined}
          className="w-32 bg-slate-700 text-white px-3 py-2 rounded border border-slate-600 text-sm"
        />
        <span className="text-sm text-slate-400">%</span>
      </div>
      {error && <p role="alert" className="text-xs text-red-400 mt-1">{error}</p>}
    </div>
  );
}

export function DriftLimitsEditor({ over, under, threshold, disabled, onChange, onClear }: DriftLimitsEditorProps) {
  return (
    <div className="space-y-3">
      <LimitField
        id="drift-over-pct"
        label="Sell when over target by"
        prop={over}
        threshold={threshold}
        disabled={disabled}
        field="over"
        onChange={onChange}
      />
      <LimitField
        id="drift-under-pct"
        label="Buy when under target by"
        prop={under}
        threshold={threshold}
        disabled={disabled}
        field="under"
        onChange={onChange}
      />
      <button
        type="button"
        onClick={onClear}
        disabled={disabled}
        className="text-xs text-slate-300 underline disabled:opacity-50"
      >
        Use one value for both
      </button>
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

// The original threshold slider (applies to both sides), with the optional separate limits beneath it.
export function DriftControls({
  threshold, over, under, disabled, onThresholdChange, onPatch, onClear,
}: DriftControlsProps) {
  return (
    <div className="space-y-3">
      <div>
        <label htmlFor="drift-threshold" className="block text-sm font-medium text-slate-300 mb-1">
          Drift threshold (applies to both unless overridden below)
        </label>
        <div className="flex items-center gap-2">
          <input
            id="drift-threshold"
            type="range"
            min="1"
            max="10"
            value={threshold}
            onChange={(e) => onThresholdChange(parseInt(e.target.value, 10))}
            disabled={disabled}
            className="flex-1 h-2 bg-slate-600 rounded-lg appearance-none cursor-pointer accent-slate-400"
          />
          <span className="text-sm text-white font-mono w-8 text-right">{threshold}%</span>
        </div>
      </div>
      <div>
        <p className="text-sm font-medium text-slate-300 mb-2">Optional: separate limits</p>
        <DriftLimitsEditor
          over={over}
          under={under}
          threshold={threshold}
          disabled={disabled}
          onChange={onPatch}
          onClear={onClear}
        />
      </div>
    </div>
  );
}
