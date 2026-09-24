import { describe, expect, test } from 'vitest'
import { render, screen } from '@testing-library/react'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { B, Li, Sec } from './HelpModal'

const gamesDir = join(dirname(fileURLToPath(import.meta.url)), 'games')

function tsxFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) return tsxFiles(full)
    return name.endsWith('.tsx') && !name.includes('.test.') ? [full] : []
  })
}

describe('shared help-modal primitives', () => {
  test('render the section, bullet, and bold markup every game used', () => {
    render(
      <Sec title="Rules">
        <ul><Li>Draw a <B>card</B></Li></ul>
      </Sec>,
    )
    const heading = screen.getByRole('heading', { name: 'Rules' })
    expect(heading.className).toBe('text-sm font-semibold text-slate-200 mb-1')
    expect(heading.parentElement?.className).toBe('mb-4')
    const item = screen.getByRole('listitem')
    expect(item.className).toBe('flex gap-1.5 text-xs')
    expect(item.textContent).toBe('•Draw a card')
    expect(screen.getByText('card').className).toBe('text-white font-medium')
  })

  test('are defined once — no game pastes its own copy', () => {
    const copies = tsxFiles(gamesDir)
      .filter((f) => /^function (Sec|Section|Li|B)\(/m.test(readFileSync(f, 'utf8')))
      .map((f) => relative(gamesDir, f))
    expect(copies).toEqual([])
  })
})
