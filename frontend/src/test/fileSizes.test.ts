import { describe, expect, test } from 'vitest'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * Frontend mirror of backend/tests/test_file_sizes.py (CLAUDE.md: files max
 * ~1200 lines). Pre-existing offenders are pinned at their current length —
 * a ratchet: they may shrink, never grow, and the ceiling is lowered (never
 * raised) as each one is split. New files get the plain cap.
 */
const MAX_FILE_LINES = 1200

// Pure data tables (word lists, sample fixtures) — no logic to split.
const DATA_EXEMPT = new Set([
  'pages/games/components/games/wordle/validGuesses.ts',
  'pages/games/components/games/wordle/answerList.ts',
])

// Tracked debt: split order and seams recorded in docs/TECH_DEBT.md.
const RATCHETED: Record<string, number> = {
  'pages/games/audio/songFactory.ts': 1587,
  'pages/games/components/games/lode-runner/LodeRunner.tsx': 1440,
  'pages/games/components/games/dino-runner/DinoRunner.tsx': 1404,
  'components/account/PortfolioManagement.tsx': 1304,
}

const srcRoot = join(dirname(fileURLToPath(import.meta.url)), '..')

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) return sourceFiles(full)
    const isSource = /\.(ts|tsx)$/.test(name) && !/\.test\.(ts|tsx)$/.test(name)
    return isSource ? [full] : []
  })
}

function lineCount(path: string): number {
  const text = readFileSync(path, 'utf8')
  return text.endsWith('\n') ? text.split('\n').length - 1 : text.split('\n').length
}

describe('frontend file-size ratchet', () => {
  const sizes = new Map(
    sourceFiles(srcRoot).map((f) => [relative(srcRoot, f).split('\\').join('/'), lineCount(f)]),
  )

  test('no source file exceeds its cap', () => {
    const offenders = [...sizes]
      .filter(([rel]) => !DATA_EXEMPT.has(rel))
      .filter(([rel, n]) => n > (RATCHETED[rel] ?? MAX_FILE_LINES))
      .map(([rel, n]) => `${rel}: ${n} lines (cap ${RATCHETED[rel] ?? MAX_FILE_LINES})`)
    expect(offenders).toEqual([])
  })

  test('ratchet entries stay honest (exist and still exceed the base cap)', () => {
    const stale = Object.keys(RATCHETED).filter(
      (rel) => !sizes.has(rel) || (sizes.get(rel) ?? 0) <= MAX_FILE_LINES,
    )
    expect(stale).toEqual([])
  })
})
