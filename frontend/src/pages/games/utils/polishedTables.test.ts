import { describe, test, expect, beforeEach } from 'vitest'
import {
  POLISHED_TABLES,
  getTableChoice,
  setTableChoice,
  hasPolishedTable,
} from './polishedTables'

beforeEach(() => {
  localStorage.clear()
})

describe('polished tables registry', () => {
  test('war maps to the stable engine gameId, not display text', () => {
    expect(POLISHED_TABLES.war.gameId).toBe('war')
  })

  test('classic is the default, even for games with a polished view', () => {
    expect(getTableChoice('war')).toBe('classic')
  })

  test('choice persists per slug and unknown values fall back to classic', () => {
    setTableChoice('war', 'polished')
    expect(getTableChoice('war')).toBe('polished')
    expect(getTableChoice('spades')).toBe('classic')
    localStorage.setItem('zg-table-choice:war', 'velvet')
    expect(getTableChoice('war')).toBe('classic')
  })

  test('hasPolishedTable is true only for mounted games', () => {
    expect(hasPolishedTable('war')).toBe(true)
    expect(hasPolishedTable('spades')).toBe(false)
  })
})
