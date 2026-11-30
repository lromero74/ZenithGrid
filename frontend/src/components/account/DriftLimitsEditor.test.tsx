import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { DriftLimitsEditor } from './DriftLimitsEditor';

const base = { over: null as number | null, under: null as number | null, threshold: 5, disabled: false };

describe('DriftLimitsEditor', () => {
  it('shows the legacy threshold as the placeholder when no override is set', () => {
    render(<DriftLimitsEditor {...base} onChange={vi.fn()} onClear={vi.fn()} />);
    expect(screen.getByLabelText(/Sell when over target by/i)).toHaveAttribute('placeholder', 'same as threshold (5%)');
    expect(screen.getByLabelText(/Buy when under target by/i)).toHaveAttribute('placeholder', 'same as threshold (5%)');
  });

  it('sends the over limit when it is typed', () => {
    const onChange = vi.fn();
    render(<DriftLimitsEditor {...base} onChange={onChange} onClear={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/Sell when over target by/i), { target: { value: '12' } });
    expect(onChange).toHaveBeenCalledWith({ drift_over_pct: 12 });
  });

  it('clears the over limit (back to the threshold) when the field is emptied', () => {
    const onChange = vi.fn();
    render(<DriftLimitsEditor {...base} over={10} onChange={onChange} onClear={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/Sell when over target by/i), { target: { value: '' } });
    expect(onChange).toHaveBeenCalledWith({ clear_drift_over_pct: true });
  });

  it('rejects out-of-range values without sending them', () => {
    const onChange = vi.fn();
    render(<DriftLimitsEditor {...base} onChange={onChange} onClear={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/Buy when under target by/i), { target: { value: '150' } });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText(/between 0 and 100/i)).toBeInTheDocument();
  });

  it('"Use one value for both" clears both overrides', () => {
    const onClear = vi.fn();
    render(<DriftLimitsEditor {...base} over={10} under={2} onChange={vi.fn()} onClear={onClear} />);
    fireEvent.click(screen.getByRole('button', { name: /use one value for both/i }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it('is read-only when disabled', () => {
    render(<DriftLimitsEditor {...base} disabled onChange={vi.fn()} onClear={vi.fn()} />);
    expect(screen.getByLabelText(/Sell when over target by/i)).toBeDisabled();
    expect(screen.getByLabelText(/Buy when under target by/i)).toBeDisabled();
  });
});

import { DriftControls } from './DriftLimitsEditor';

describe('DriftControls (threshold slider kept, overrides below it)', () => {
  const props = {
    threshold: 5, over: null as number | null, under: null as number | null, disabled: false,
  };

  it('keeps the original threshold slider and sends drift_threshold_pct when it moves', () => {
    const onThresholdChange = vi.fn();
    render(<DriftControls {...props} onThresholdChange={onThresholdChange} onPatch={vi.fn()} onClear={vi.fn()} />);
    const slider = screen.getByLabelText(/Drift threshold \(applies to both unless overridden below\)/i);
    expect(slider).toHaveAttribute('type', 'range');
    expect(slider).toHaveAttribute('min', '1');
    expect(slider).toHaveAttribute('max', '10');
    fireEvent.change(slider, { target: { value: '7' } });
    expect(onThresholdChange).toHaveBeenCalledWith(7);
  });

  it('updates the override placeholder when the threshold slider changes', () => {
    const { rerender } = render(
      <DriftControls {...props} onThresholdChange={vi.fn()} onPatch={vi.fn()} onClear={vi.fn()} />,
    );
    expect(screen.getByLabelText(/Sell when over target by/i)).toHaveAttribute('placeholder', 'same as threshold (5%)');
    rerender(<DriftControls {...props} threshold={7} onThresholdChange={vi.fn()} onPatch={vi.fn()} onClear={vi.fn()} />);
    expect(screen.getByLabelText(/Sell when over target by/i)).toHaveAttribute('placeholder', 'same as threshold (7%)');
  });
});
