import { describe, it, expect } from 'vitest'
import { fileURLToPath } from 'node:url'
import { dirname, join, relative } from 'node:path'
import { readFileSync } from 'node:fs'

/**
 * Mobile containment guard for the position/account modal family.
 *
 * Why this exists: a sweep found modals rendered as
 * `fixed inset-0 ... flex items-center justify-center` whose panel had no
 * viewport-relative max-height and no scrollable region. On a phone — worst
 * on a landscape phone at ~360-400px tall — the panel is clipped at BOTH ends:
 * the header (and therefore the close button) scrolls out of reach and the
 * footer actions become unclickable.
 *
 * The invariant every dialog in scope must satisfy (the pattern established by
 * `components/DonationModal.tsx`):
 *
 *   1. the panel caps its height against the viewport (`max-h-[..vh]`)
 *      and lays out as a column (`flex flex-col`), so the header/body/footer
 *      proportions are respected instead of the panel overflowing its box;
 *   2. the BODY is the scroll region (`overflow-y-auto` + `flex-1`);
 *   3. the header and the footer are outside that scroll region and do not
 *      shrink (`shrink-0`), so on a short landscape viewport the close button
 *      and the confirm/cancel actions stay visible and reachable.
 *
 * jsdom has no layout engine, so real pixel overflow cannot be measured here;
 * this scans the component source for the class contract above, which is a
 * durable regression guard for exactly the bug that shipped. (Same approach as
 * `mobileResponsiveGrids.test.ts`, which documents the same limitation.)
 *
 * Full-screen game overlays (DinoRunner, ChessMultiplayer, MultiplayerWrapper,
 * RaceOverlay) are intentionally excluded upstream — they are not dialogs.
 */

const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..')

/** The files this guard owns. Keep in sync with the audit scope. */
const IN_SCOPE = [
  'components/positions/PanicSellModal.tsx',
  'components/positions/AddFundsModal.tsx',
  'components/positions/SlippageWarningModal.tsx',
  'components/account/AddAccountModal.tsx',
  'components/account/ResetTradeHistoryModal.tsx',
  'pages/positions/components/modals/NotesModal.tsx',
] as const

/** Viewport-relative height cap: max-h-[95vh], max-h-[90dvh], ... */
const VIEWPORT_MAX_H = /max-h-\[\d+(?:d?vh)\]/
/** Viewport-relative height cap as a responsive variant: sm:max-h-[90vh], ... */
const RESPONSIVE_MAX_H = /sm:max-h-\[\d+(?:d?vh)\]/
/** A body that is both the flex filler and the scroll container (any order). */
const SCROLL_BODY = /className="(?=[^"]*\boverflow-y-auto\b)(?=[^"]*\bflex-1\b)[^"]*"/

function read(rel: string): string {
  return readFileSync(join(srcDir, rel), 'utf8')
}

/** The panel element: the first `className=` line after the fixed overlay. */
function panelClassName(rel: string): string {
  const lines = read(rel).split('\n')
  const overlayIdx = lines.findIndex((l) => /fixed inset-0/.test(l) && /items-center/.test(l))
  expect(overlayIdx, `${rel}: expected a "fixed inset-0 ... items-center" overlay`).toBeGreaterThan(-1)
  for (let i = overlayIdx + 1; i < lines.length; i++) {
    const m = lines[i].match(/className="([^"]*)"/)
    if (m) return m[1]
  }
  throw new Error(`${rel}: no panel className found after the overlay`)
}

const HINT = (rel: string, detail: string) =>
  `${relative(srcDir, join(srcDir, rel))}: ${detail}\n` +
  '  Mirror components/DonationModal.tsx — panel "max-h-[95vh] flex flex-col", ' +
  'body "overflow-y-auto flex-1", header and footer "shrink-0" outside the scroll region.'

describe('position/account modal viewport containment', () => {
  it.each(IN_SCOPE)('%s caps the panel height against the viewport', (rel) => {
    const panel = panelClassName(rel)
    expect(
      VIEWPORT_MAX_H.test(panel) || RESPONSIVE_MAX_H.test(panel),
      HINT(rel, `panel has no viewport-relative max-height (panel: "${panel}")`),
    ).toBe(true)
  })

  it.each(IN_SCOPE)('%s lays the panel out as a column so footer pinning works', (rel) => {
    const panel = panelClassName(rel)
    expect(
      /\bflex\b/.test(panel) && /\bflex-col\b/.test(panel),
      HINT(rel, `panel must be "flex flex-col" (panel: "${panel}")`),
    ).toBe(true)
  })

  it.each(IN_SCOPE)('%s scrolls the body, not the whole panel', (rel) => {
    const src = read(rel)
    expect(
      SCROLL_BODY.test(src),
      HINT(rel, 'expected a body div with both "overflow-y-auto" and "flex-1"'),
    ).toBe(true)
  })

  it.each(IN_SCOPE)('%s pins the header outside the scroll region', (rel) => {
    const src = read(rel)
    expect(
      /className="[^"]*\bshrink-0\b[^"]*"[^>]*>\s*\n/.test(src),
      HINT(rel, 'the header region (which holds the close button) must be shrink-0'),
    ).toBe(true)
  })

  it.each(IN_SCOPE)('%s pins any footer outside the scroll region', (rel) => {
    const src = read(rel)
    // A modal's footer is the LAST `border-t` region in the source (the topmost
    // one is an inner divider inside the scrolling body, e.g. the slippage
    // "Slippage cost" rule). If a modal has such a region it must be shrink-0
    // and it must sit below the scroll body. Modals whose actions live inside
    // the step body (PanicSell, ResetTradeHistory) have no footer region and
    // need no footer rule.
    const bodyIdx = src.search(SCROLL_BODY)
    const borders = [...src.matchAll(/className="[^"]*border-t[^"]*"/g)]
    const last = borders.length > 0 ? borders[borders.length - 1] : null
    if (last && last.index !== undefined && last.index > bodyIdx) {
      expect(
        /\bshrink-0\b/.test(last[0]),
        HINT(rel, `the footer region must be shrink-0 so confirm/cancel stay visible (found ${last[0]})`),
      ).toBe(true)
    }
  })
})

describe('modal button rows wrap instead of overflowing', () => {
  it('AddFundsModal quick-select buttons wrap on narrow portrait widths', () => {
    const src = read('components/positions/AddFundsModal.tsx')
    expect(
      /className="[^"]*\bflex-wrap\b[^"]*"[^>]*>\s*\n\s*\{\[10, 25, 50, 75, 100\]/.test(src),
      'AddFundsModal quick-select row (10/25/50/75/100%) must use flex-wrap ' +
        'so the five buttons stack instead of overflowing a narrow phone',
    ).toBe(true)
  })
})

describe('short landscape viewports', () => {
  it.each([
    'components/reports/GoalForm.tsx',
    'components/reports/CopyGoalModal.tsx',
    'components/reports/ScheduleForm.tsx',
    'pages/Charts.tsx',
    ...IN_SCOPE,
  ])('%s uses scrollable, overflow-safe centering', (rel) => {
    const overlays = read(rel).split('\n').filter(line =>
      line.includes('fixed inset-0') && line.includes('items-center'))
    expect(overlays.length).toBeGreaterThan(0)
    for (const overlay of overlays) expect(overlay).toContain('modal-viewport')
  })

  it('provides a scroll fallback when the panel exceeds the available height', () => {
    const css = read('index.css').match(/\.modal-viewport\.items-center\s*\{([^}]*)\}/)?.[1]
    expect(css).toContain('overflow-y: auto')
    expect(css).toContain('align-items: safe center')
  })
})

describe('variable-height dialog content', () => {
  it.each([
    'components/news/SourceSubscriptionsModal.tsx',
    'components/account/DebtCeilingModal.tsx',
    'pages/news/components/ArticlePreviewModal.tsx',
  ])('%s scrolls its panel without guessing the height of controls', (rel) => {
    expect(read(rel)).toContain('max-h-full overflow-y-auto')
    expect(read(rel)).not.toMatch(/max-h-\[calc\(\d+vh-\d+px\)\]/)
  })

  it('uses the full iPhone launch viewport and protects the header controls', () => {
    const html = read('../index.html')
    expect(html).toContain('viewport-fit=cover')
    expect(html).toContain('name="apple-mobile-web-app-status-bar-style" content="black-translucent"')
    expect(read('App.tsx')).toContain('app-header')
    for (const edge of ['top', 'right', 'bottom', 'left']) {
      expect(read('index.css')).toContain('env(safe-area-inset-' + edge)
    }
  })
})

it('discounts a stale portrait inset only on short landscape screens with side insets', () => {
  const css = read('index.css')
  const landscape = css.match(/@media \(orientation: landscape\) and \(max-height: 500px\)[^{]*\{[^}]+/)?.[0]
  expect(landscape).toContain('min(var(--safe-left), var(--safe-right))')
  expect(landscape).toContain('--safe-top: max(0px,')
})
