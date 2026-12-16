import { describe, it, expect } from 'vitest';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { readFileSync } from 'node:fs';

/**
 * Header responsive-layout guard.
 *
 * Why this exists: at laptop widths (verified 1147px, clean at 1920px) the
 * desktop header row overflowed the viewport. The account block and Sign Out
 * control rendered off-screen (clipped by the root overflow-x-clip), the
 * logo/title block was crushed into multi-line wraps, and the version text
 * wrapped to three lines. Root cause: the lg desktop row packs brand, season
 * pill, paper toggle, account switcher, BTC/ETH prices, account value, a
 * decorative icon, and the account block into one non-wrapping flex row whose
 * natural width exceeds laptop viewports; the title was the only flexible
 * item and absorbed all the shrink.
 *
 * The fix keeps the full desktop row but stops the squeeze: secondary blocks
 * (season pill, BTC/ETH prices, decorative icon) only appear at 2xl — the
 * same breakpoint where nav labels appear — the title truncates instead of
 * wrapping, and the account block never shrinks. jsdom has no layout engine,
 * so this scans the source for that responsive contract, matching the
 * mobileResponsiveGrids guard pattern.
 */

const appPath = join(dirname(fileURLToPath(import.meta.url)), '..', 'App.tsx');
const source = readFileSync(appPath, 'utf8');

function desktopHeaderBlock(): string {
  const start = source.indexOf('Desktop layout');
  const end = source.indexOf('Compact layout');
  expect(start).toBeGreaterThan(-1);
  expect(end).toBeGreaterThan(start);
  return source.slice(start, end);
}

describe('header responsive layout', () => {
  const block = desktopHeaderBlock();

  it('keeps the account block from shrinking off-screen', () => {
    const accountLine = block
      .split('\n')
      .find((line) => line.includes('border-l border-slate-600'));
    expect(accountLine).toBeDefined();
    expect(accountLine).toContain('shrink-0');
    expect(block).toContain('Logged in as');
    expect(block).toContain('title="Sign Out"');
  });

  it('truncates the title block instead of wrapping it', () => {
    const titleLine = block.split('\n').find((line) => line.includes('<h1'));
    expect(titleLine).toContain('truncate');
    const taglineLine = block
      .split('\n')
      .find((line) => line.includes('text-sm text-slate-400'));
    expect(taglineLine).toContain('truncate');
    const truckLine = block.split('\n').find((line) => line.includes('<Truck'));
    expect(truckLine).toContain('shrink-0');
  });

  it('shows secondary header blocks only at 2xl, with the nav labels', () => {
    // Season pill (desktop standalone) joins the 2xl tier.
    expect(block).toContain('hidden 2xl:flex');
    // BTC price, ETH price, and the decorative DollarSign icon.
    const secondaryBlocks = block.match(/hidden 2xl:block/g) ?? [];
    expect(secondaryBlocks.length).toBeGreaterThanOrEqual(3);
    // Nav labels use the same intentional 2xl breakpoint.
    expect(source).toContain('hidden 2xl:inline');
  });
});
