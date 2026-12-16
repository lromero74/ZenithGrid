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
 * The first fix stopped the squeeze (secondary blocks at 2xl, title
 * truncates, account block never shrinks) but over-truncated the
 * tagline/version line: the version button sat at the end of a truncating
 * paragraph, so the version string was the first thing cut, and the account
 * switcher's uncapped label width squeezed the brand block even at 1920px
 * (the Tailwind container caps content at 1536px there).
 *
 * The contract now: the tagline truncates first, the version string never
 * truncates (own nowrap, shrink-0 element), the account-switcher trigger
 * label is width-capped so long account names ellipsize on the selector
 * instead of squeezing the brand, and Sign Out carries an accessible name
 * plus a visible text label at 2xl. jsdom has no layout engine, so this
 * scans the source for that responsive contract, matching the
 * mobileResponsiveGrids guard pattern.
 */

const testDir = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(join(testDir, '..', 'App.tsx'), 'utf8');
const switcherSource = readFileSync(
  join(testDir, '..', 'components', 'account', 'AccountSwitcher.tsx'),
  'utf8',
);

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

  it('truncates the title instead of wrapping it', () => {
    const titleLine = block.split('\n').find((line) => line.includes('<h1'));
    expect(titleLine).toContain('truncate');
    const truckLine = block.split('\n').find((line) => line.includes('<Truck'));
    expect(truckLine).toContain('shrink-0');
  });

  it('never truncates the version string; the tagline truncates first', () => {
    // The tagline lives in its own truncating span inside a flex row, so it
    // absorbs the shrink.
    const taglineSpan = block
      .split('\n')
      .find((line) => line.includes('{brand.tagline}'));
    expect(taglineSpan).toBeDefined();
    expect(taglineSpan).toContain('truncate');
    expect(taglineSpan).toContain('min-w-0');
    // The version button (appVersion + FrontendBuildLabel) must not shrink
    // or wrap: its full "vX.Y.Z · UI vX.Y.Z (sha)" text stays legible.
    const versionButton = block
      .split('\n')
      .find((line) => line.includes('title="Click to view changelog"'));
    expect(versionButton).toBeDefined();
    const versionButtonClass = block
      .slice(0, block.indexOf('title="Click to view changelog"'))
      .split('\n')
      .filter((line) => line.includes('className='))
      .pop();
    expect(versionButtonClass).toContain('whitespace-nowrap');
    expect(versionButtonClass).toContain('shrink-0');
    // The tagline paragraph itself no longer truncates as a whole (that cut
    // the version text off the end).
    const taglinePara = block
      .split('\n')
      .find((line) => line.includes('text-sm text-slate-400'));
    expect(taglinePara).toContain('flex');
    expect(taglinePara).not.toContain('truncate');
    // The brand block must not carry min-w-0: its automatic minimum size
    // (logo + nowrap version width) is the floor that keeps the version
    // string whole instead of letting it paint-overflow the squeezed row.
    const brandLine = block
      .split('\n')
      .find((line) => line.includes('flex items-center space-x-3'));
    expect(brandLine).toBeDefined();
    expect(brandLine).not.toContain('min-w-0');
  });

  it('caps the account-switcher label width so it cannot squeeze the brand', () => {
    const triggerButton = switcherSource
      .split('\n')
      .find((line) => line.includes('h-[38px]'));
    expect(triggerButton).toBeDefined();
    expect(triggerButton).toMatch(/max-w-\[/);
    // The selected account name keeps its own truncating span.
    const nameSpanClass = switcherSource
      .slice(0, switcherSource.indexOf("selectedAccount?.name || 'Select Account'"))
      .split('\n')
      .filter((line) => line.includes('className='))
      .pop();
    expect(nameSpanClass).toContain('truncate');
  });

  it('gives Sign Out an accessible name and a visible label at wide widths', () => {
    expect(block).toContain('aria-label="Sign Out"');
    const signOutText = block
      .split('\n')
      .find((line) => line.includes('>Sign Out</span>'));
    expect(signOutText).toBeDefined();
    expect(signOutText).toContain('hidden');
    expect(signOutText).toContain('2xl:inline');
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
