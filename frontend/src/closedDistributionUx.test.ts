import { readdirSync, readFileSync } from 'node:fs'
import { extname, join } from 'node:path'
import { describe, expect, it } from 'vitest'

const SOURCE_ROOT = join(process.cwd(), 'src')
const MAINTENANCE_PAGE = join(process.cwd(), 'maintenance.html')

function shippedTsxSources(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) return shippedTsxSources(path)
    if (extname(path) !== '.tsx' || path.endsWith('.test.tsx')) return []
    return [readFileSync(path, 'utf8')]
  })
}

function source(relativePath: string): string {
  return readFileSync(join(SOURCE_ROOT, relativePath), 'utf8')
}

describe('closed distribution UX', () => {
  it('does not advertise ZenithGrid as open source or link to its source repository', () => {
    const shippedUx = [
      ...shippedTsxSources(SOURCE_ROOT),
      readFileSync(MAINTENANCE_PAGE, 'utf8'),
    ].join('\n')

    expect(shippedUx).not.toMatch(/open[\s-]+source/i)
    expect(shippedUx).not.toMatch(/github\.com\/lromero74\/zenithgrid/i)
  })

  it('keeps the closed-distribution product wording on public and authenticated surfaces', () => {
    const productWording = 'Zenith Grid</span> is a Romero Tech Solutions product'

    expect(source('App.tsx')).toContain(productWording)
    expect(source('pages/Login.tsx')).toContain(productWording)
    expect(source('components/AboutModal.tsx')).toContain(productWording)
    expect(readFileSync(MAINTENANCE_PAGE, 'utf8')).toContain(productWording)
  })

  it('keeps restricted-account guidance product-owned and paper-trading focused', () => {
    const accountManagement = source('components/account/AccountsManagement.tsx')

    expect(accountManagement).toContain(
      'Live exchange access is limited while we evaluate future availability.'
    )
    expect(accountManagement).toContain(
      'Paper trading remains available for strategy setup and evaluation.'
    )
    expect(accountManagement).not.toMatch(/https?:\/\/(?:www\.)?(?:3commas\.io|cryptohopper\.com)/i)

    const paperTradingToggle = source('components/account/PaperTradingToggle.tsx')
    expect(paperTradingToggle).toContain('Live exchange access is currently limited.')
    expect(paperTradingToggle).toContain('Paper trading remains available.')
  })
})
