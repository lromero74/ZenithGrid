import { describe, test, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { NewsFilterBar } from './NewsFilterBar'

function renderBar(overrides: Partial<ComponentProps<typeof NewsFilterBar>> = {}) {
  return render(
    <NewsFilterBar
      activeTab="articles"
      seenFilter="all"
      setSeenFilter={vi.fn()}
      seenVideoFilter="all"
      setSeenVideoFilter={vi.fn()}
      setCurrentPage={vi.fn()}
      setVideoPage={vi.fn()}
      fullArticlesOnly={false}
      setFullArticlesOnly={vi.fn()}
      hasVisibleItems={true}
      onBulkMarkAll={vi.fn()}
      {...overrides}
    />,
  )
}

describe('NewsFilterBar tap targets', () => {
  test('gives All / Unread / Read / Broken and action buttons a 44px target', () => {
    renderBar()

    for (const name of ['All', 'Unread', 'Read', 'Broken', 'Full articles', 'Mark all read']) {
      expect(screen.getByRole('button', { name }).className).toContain('min-h-11')
    }
  })

  test('gives video filter and bulk-mark buttons a 44px target', () => {
    renderBar({
      activeTab: 'videos',
      hasVisibleItems: true,
    })

    for (const name of ['All', 'Unwatched', 'Watched', 'Mark all watched']) {
      expect(screen.getByRole('button', { name }).className).toContain('min-h-11')
    }
  })
})
