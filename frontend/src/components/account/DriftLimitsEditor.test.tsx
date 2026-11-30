import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { DriftControls, DRIFT_SLIDER_MAX, SINGLE_SLIDER_MAX } from './DriftLimitsEditor';

const base = { threshold: 5, over: null as number | null, under: null as number | null, disabled: false };

describe('DriftControls redesign (single by default, split on demand)', () => {
  it('the constants: single slider capped at the backend (10), split sliders at 25', () => {
    expect(SINGLE_SLIDER_MAX).toBe(10);
    expect(DRIFT_SLIDER_MAX).toBe(25);
  });

  it('default single mode renders one threshold slider at max 10', () => {
    render(<DriftControls {...base} onThresholdChange={vi.fn()} onPatch={vi.fn()} onClear={vi.fn()} />);
    expect(screen.getAllByRole('slider')).toHaveLength(1);
    expect(screen.getByRole('slider', { name: /Rebalance when off target by/i })).toHaveAttribute('max', '10');
    expect(screen.queryByRole('slider', { name: /Sell when over target by/i })).toBeNull();
  });

  it('toggling to split shows two sliders at max 25 initialised to the threshold and emits both values', () => {
    const onPatch = vi.fn();
    render(<DriftControls {...base} onThresholdChange={vi.fn()} onPatch={onPatch} onClear={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Set sell and buy separately/i }));
    expect(onPatch).toHaveBeenCalledWith({ drift_over_pct: 5, drift_under_pct: 5 });
    expect(screen.getByRole('slider', { name: /Sell when over target by/i })).toHaveAttribute('max', '25');
    expect(screen.getByRole('slider', { name: /Buy when under target by/i })).toHaveAttribute('max', '25');
  });

  it('"Use one value for both" sends both clear flags and returns to single mode', () => {
    const onClear = vi.fn();
    render(<DriftControls {...base} over={10} under={20} onThresholdChange={vi.fn()} onPatch={vi.fn()} onClear={onClear} />);
    fireEvent.click(screen.getByRole('button', { name: /Use one value for both/i }));
    expect(onClear).toHaveBeenCalledTimes(1);
    expect(screen.getAllByRole('slider')).toHaveLength(1);
  });

  it('stored over and under render explicitly in split mode and nothing is sent on load', () => {
    const onPatch = vi.fn();
    const onClear = vi.fn();
    render(<DriftControls {...base} over={10} under={20} onThresholdChange={vi.fn()} onPatch={onPatch} onClear={onClear} />);
    expect(screen.getByRole('spinbutton', { name: /Sell when over value/i })).toHaveValue(10);
    expect(screen.getByRole('spinbutton', { name: /Buy when under value/i })).toHaveValue(20);
    expect(onPatch).not.toHaveBeenCalled();
    expect(onClear).not.toHaveBeenCalled();
  });

  it('a stored over value above the slider max shows truthfully and is not clamped', () => {
    render(<DriftControls {...base} over={40} under={5} onThresholdChange={vi.fn()} onPatch={vi.fn()} onClear={vi.fn()} />);
    expect(screen.getByRole('spinbutton', { name: /Sell when over value/i })).toHaveValue(40);
  });

  it('out-of-range typed values are rejected and not sent', () => {
    const onPatch = vi.fn();
    render(<DriftControls {...base} over={10} under={5} onThresholdChange={vi.fn()} onPatch={onPatch} onClear={vi.fn()} />);
    fireEvent.change(screen.getByRole('spinbutton', { name: /Buy when under value/i }), { target: { value: '150' } });
    expect(onPatch).not.toHaveBeenCalled();
    expect(screen.getByText(/between 0 and 100/i)).toBeInTheDocument();
  });

  it('the single slider emits the threshold', () => {
    const onThresholdChange = vi.fn();
    render(<DriftControls {...base} onThresholdChange={onThresholdChange} onPatch={vi.fn()} onClear={vi.fn()} />);
    fireEvent.change(screen.getByRole('slider', { name: /Rebalance when off target by/i }), { target: { value: '7' } });
    expect(onThresholdChange).toHaveBeenCalledWith(7);
  });
});
