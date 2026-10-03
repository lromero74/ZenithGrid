import { describe, it, expect } from 'vitest';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { readFileSync } from 'node:fs';

/**
 * Mobile-responsiveness guard for the LimitCloseModal panel.
 *
 * Why this exists: the modal panel had no height cap, the overlay centred it
 * with `items-center`, and the long body had no `overflow-y-auto`. On a phone
 * the panel was taller than the viewport, so it was clipped at BOTH ends and
 * the title/close button became unreachable. The DepthChart side column was
 * also hardcoded `w-32` at every viewport, squeezing the price input on a
 * 360-390px screen.
 *
 * jsdom has no layout engine, so we cannot measure pixel clipping here; we
 * assert the structural invariant the established DonationModal pattern
 * already encodes: a viewport-capped flex-column panel, a flex-1 scrolling
 * body, a pinned (non-shrinking) footer outside that scroll area, and a
 * breakpoint-gated DepthChart column.
 */

const modalPath = join(
  dirname(fileURLToPath(import.meta.url)),
  '..',
  'components',
  'positions',
  'LimitCloseModal.tsx'
);
const source = readFileSync(modalPath, 'utf8');
const lines = source.split('\n');

/** The className of the first element opening with the given literal. */
function classNameFor(marker: string): string {
  const idx = lines.findIndex((l) => l.includes(marker));
  expect(idx, `no line contains ${JSON.stringify(marker)}`).toBeGreaterThanOrEqual(0);
  // className may be on this line or the next few (multi-line attributes).
  return lines.slice(idx, idx + 4).join(' ');
}

describe('LimitCloseModal mobile layout', () => {
  it('caps the panel height against the viewport', () => {
    const panel = classNameFor('bg-slate-800 rounded-lg');
    expect(panel).toMatch(/max-h-\[\d+vh\]/);
  });

  it('lays the panel out as a flex column so header/body/footer can stack', () => {
    const panel = classNameFor('bg-slate-800 rounded-lg');
    expect(panel).toMatch(/flex flex-col/);
  });

  it('makes the body the scrolling region and keeps the footer pinned', () => {
    const body = classNameFor('{/* Body */}');
    expect(body).toMatch(/overflow-y-auto/);
    expect(body).toMatch(/flex-1/);

    // The footer must not shrink or scroll away with the body.
    const footer = classNameFor('{/* Footer */}');
    expect(footer).toMatch(/shrink-0/);
  });

  it('does not let the overlay centre an uncapped, unclipped panel', () => {
    const overlay = classNameFor('fixed inset-0 bg-black/50');
    expect(overlay).not.toMatch(/items-center/);
  });

  it('hides the DepthChart side column on small viewports', () => {
    const depthCol = classNameFor('w-32 shrink-0 border-l');
    expect(depthCol).toMatch(/hidden\s+sm:block/);
  });
});