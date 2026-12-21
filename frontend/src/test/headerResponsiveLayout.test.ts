import { describe, it, expect } from 'vitest';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { readFileSync } from 'node:fs';

/**
 * Header responsive-layout guard.
 *
 * Why this exists: the desktop header row has broken three times.
 *  1. At laptop widths (verified 1147px) the row overflowed the viewport:
 *     the account block and Sign Out rendered off-screen (clipped by the
 *     root overflow-x-clip), the logo/title block was crushed into
 *     multi-line wraps, and the version text wrapped to three lines.
 *  2. The first fix stopped the squeeze but over-truncated the
 *     tagline/version line: the version button sat at the end of a
 *     truncating paragraph, so the version string was the first thing cut,
 *     and the account switcher's uncapped label width squeezed the brand
 *     block even at 1920px (the Tailwind container caps content at 1536px).
 *  3. The second fix made the version non-truncating inline on the tagline
 *     line and floored the brand block at logo + inline version width. The
 *     version became legible, but brand floor + shrink-0 right cluster
 *     exceeded the 1536px-capped container and Sign Out clipped again
 *     (Louis's v5.0.8 screenshot: only a sliver of the Sign Out icon
 *     visible at the right edge).
 *
 * The geometry contract now, budgeted explicitly against the container
 * content widths (lg 976px, xl 1232px, 2xl 1488px after px-6 padding):
 *  - The version lives on its own line under the tagline (brand text stack:
 *    title / tagline / version), never inline on the truncating tagline
 *    line, so the brand block's width is the widest single line (~239px),
 *    not tagline + version (~420px). The version row wraps so an
 *    "update available" note cannot widen the brand either.
 *  - The brand block is capped (max-w) and shrinkable (min-w-0 chain), so
 *    the tagline is the shock absorber; the brand floor is logo + version
 *    width (~229px).
 *  - The right cluster is shrinkable (min-w-0, no shrink-0): the account
 *    switcher (capped label, truncating name) absorbs overflow. The
 *    account block and Sign Out button stay shrink-0, and the account
 *    name truncates inside its capped width, so Sign Out can never be
 *    pushed out.
 *  - The decorative DollarSign icon is gone from the row; BTC/ETH price
 *    blocks and the season pill stay in the 2xl tier.
 *  - Budget check (max-content sums vs content width): 2xl needs ~72px of
 *    absorption (switcher 240 -> 168) against a 1488px budget, min-content
 *    sum ~1350px; xl fits outright (~1081 <= 1232); lg needs ~61px
 *    (switcher 176 -> 115), min-content sum ~891 <= 976. Sign Out and the
 *    account block are inside every sum at full width.
 *
 * jsdom has no layout engine, so this scans the source for that contract,
 * matching the mobileResponsiveGrids guard pattern.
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
  const lines = block.split('\n');

  it('keeps the account block and Sign Out from shrinking off-screen', () => {
    const accountLine = lines.find((line) =>
      line.includes('border-l border-slate-600'),
    );
    expect(accountLine).toBeDefined();
    expect(accountLine).toContain('shrink-0');
    expect(block).toContain('Logged in as');
    expect(block).toContain('title="Sign Out"');
    // The Sign Out button itself never shrinks.
    const signOutButtonClass = block
      .slice(0, block.indexOf('title="Sign Out"'))
      .split('\n')
      .filter((line) => line.includes('className='))
      .pop();
    expect(signOutButtonClass).toContain('shrink-0');
    // The account name truncates inside a capped width so a long name
    // cannot widen the block and push Sign Out out.
    const nameLine = lines.find((line) =>
      line.includes('user?.display_name'),
    );
    expect(nameLine).toBeDefined();
    expect(nameLine).toContain('truncate');
    expect(nameLine).toMatch(/max-w-\[/);
  });

  it('truncates the title instead of wrapping it', () => {
    const titleLine = lines.find((line) => line.includes('<h1'));
    expect(titleLine).toContain('truncate');
    const truckLine = lines.find((line) => line.includes('<Truck'));
    expect(truckLine).toContain('shrink-0');
  });

  it('puts the version on its own line, never inline on the tagline line', () => {
    // The tagline is its own truncating paragraph: the shock absorber.
    const taglineIndex = lines.findIndex((line) =>
      line.includes('{brand.tagline}'),
    );
    expect(taglineIndex).toBeGreaterThan(-1);
    expect(lines[taglineIndex]).toContain('truncate');
    // The version button (appVersion + FrontendBuildLabel) comes after the
    // tagline paragraph closes, so the two never share a line whose width
    // is tagline + version.
    const versionIndex = lines.findIndex((line) =>
      line.includes('title="Click to view changelog"'),
    );
    expect(versionIndex).toBeGreaterThan(taglineIndex);
    const between = lines.slice(taglineIndex, versionIndex);
    expect(between.some((line) => line.includes('</p>'))).toBe(true);
    expect(lines[taglineIndex]).not.toContain('FrontendBuildLabel');
    // The version string itself never truncates or wraps.
    const versionButtonClass = block
      .slice(0, block.indexOf('title="Click to view changelog"'))
      .split('\n')
      .filter((line) => line.includes('className='))
      .pop();
    expect(versionButtonClass).toContain('whitespace-nowrap');
    expect(versionButtonClass).toContain('shrink-0');
    // The version row wraps so an "update available" note drops to a
    // second line instead of widening the brand block.
    const versionRowClass = block
      .slice(0, block.indexOf('title="Click to view changelog"'))
      .split('\n')
      .filter((line) => line.includes('flex-wrap'))
      .pop();
    expect(versionRowClass).toBeDefined();
  });

  it('caps the brand block and lets the tagline absorb shrink', () => {
    const brandLine = lines.find((line) =>
      line.includes('flex items-center space-x-3'),
    );
    expect(brandLine).toBeDefined();
    expect(brandLine).toMatch(/max-w-\[/);
    expect(brandLine).toContain('min-w-0');
    // The brand text stack can shrink below the tagline's natural width.
    const stackLine = lines[lines.indexOf(brandLine!) + 2];
    expect(stackLine).toContain('min-w-0');
  });

  it('lets the right cluster shrink via the account switcher, not Sign Out', () => {
    const clusterLine = lines.find((line) => line.includes('xl:gap-4'));
    expect(clusterLine).toBeDefined();
    expect(clusterLine).toContain('min-w-0');
    expect(clusterLine).not.toContain('shrink-0');
    // The switcher wrapper participates in the shrink chain.
    const switcherWrapper = lines.find((line) =>
      line.includes('hidden md:block'),
    );
    expect(switcherWrapper).toBeDefined();
    expect(switcherWrapper).toContain('min-w-0');
  });

  it('caps the account-switcher label width so it cannot squeeze the brand', () => {
    const triggerButton = switcherSource
      .split('\n')
      .find((line) => line.includes('h-[38px]'));
    expect(triggerButton).toBeDefined();
    expect(triggerButton).toMatch(/max-w-\[/);
    expect(triggerButton).toContain('min-w-0');
    // The selected account name keeps its own truncating span.
    const nameSpanClass = switcherSource
      .slice(0, switcherSource.indexOf("selectedAccount?.name || 'Select Account'"))
      .split('\n')
      .filter((line) => line.includes('className='))
      .pop();
    expect(nameSpanClass).toContain('truncate');
    expect(nameSpanClass).toContain('min-w-0');
  });

  it('gives Sign Out an accessible name and a visible label at wide widths', () => {
    expect(block).toContain('aria-label="Sign Out"');
    const signOutText = lines.find((line) => line.includes('>Sign Out</span>'));
    expect(signOutText).toBeDefined();
    expect(signOutText).toContain('hidden');
    expect(signOutText).toContain('2xl:inline');
  });

  it('keeps decorative and price blocks out of the row minimum width', () => {
    // The decorative DollarSign icon is gone from the desktop row: it
    // spent 60px of the 2xl budget on decoration.
    expect(block).not.toContain('<DollarSign');
    // Season pill (desktop standalone) stays in the 2xl tier.
    expect(block).toContain('hidden 2xl:flex');
    // BTC and ETH price blocks stay in the 2xl tier.
    const priceBlocks = block.match(/hidden 2xl:block/g) ?? [];
    expect(priceBlocks.length).toBeGreaterThanOrEqual(2);
    // Nav labels use the same intentional 2xl breakpoint.
    expect(source).toContain('hidden 2xl:inline');
  });
});
