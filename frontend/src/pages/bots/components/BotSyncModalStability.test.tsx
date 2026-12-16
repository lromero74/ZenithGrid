import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import type { BotSyncPreview } from '../../../services/api/bots'
import { SyncBotsModal } from './BotLinkModals'

const paperAcc = {
  id: 1,
  name: 'Paper',
  is_active: true,
  is_paper_trading: true,
} as Account
const liveAcc = {
  id: 2,
  name: 'Coinbase Live',
  is_active: true,
  is_paper_trading: false,
} as Account
const accounts = [paperAcc, liveAcc]

const baseBot = {
  id: 10,
  name: 'Grid Bot',
  account_id: 1,
  link_group_id: 'grp-1',
  linked_account_ids: [1, 2],
  in_sync: false,
} as Bot

const paperSibling = { id: 11, name: 'Twin Paper', account_id: 1 } as Bot
const liveSibling = {
  id: 12,
  name: 'Twin Live',
  account_id: 2,
  in_sync: false,
} as Bot

// Sixteen added pairs, mirroring the live 06:03 Pacific verification
// where a 16-line diff made the modal taller than the in-sync modal.
const driftedPreview: BotSyncPreview = {
  '11': {
    in_sync: false,
    field_diffs: [{ field: 'budget_percentage', source: 10, target: 5 }],
    added_pairs: [
      'ALIGN-USDC',
      'AXIS-USDC',
      'BASECAT-USDC',
      'BLUECHIP-USDC',
      'CARD-USDC',
      'CP-USDC',
      'CT-USDC',
      'DATA-USDC',
      'DRB-USDC',
      'GRASS-USDC',
      'GRVT-USDC',
      'PEARL-USDC',
      'PONS-USDC',
      'RITUAL-USDC',
      'STABLE-USDC',
      'WHUF-USDC',
    ],
    removed_pairs: ['BTC-USD'],
    sibling_account_id: 2,
    sibling_account_name: 'Coinbase Live',
  },
}

const inSyncPreview: BotSyncPreview = {
  '11': {
    in_sync: true,
    field_diffs: [],
    added_pairs: [],
    removed_pairs: [],
    sibling_account_id: 2,
    sibling_account_name: 'Coinbase Live',
  },
}

const settlePreview = () => act(async () => {})

function renderModal(
  fetchPreview: (id: number, scope: 'all' | 'definition') => Promise<BotSyncPreview>,
  overrides: Partial<React.ComponentProps<typeof SyncBotsModal>> = {},
) {
  return render(
    <SyncBotsModal
      isOpen
      bot={baseBot}
      siblings={[paperSibling]}
      accounts={accounts}
      onClose={() => {}}
      onSubmit={() => {}}
      fetchPreview={fetchPreview}
      {...overrides}
    />,
  )
}

describe('SyncBotsModal dimensional stability', () => {
  it('keeps the shell fixed-height and the preview in a scroll region across loading, loaded, and refetch', async () => {
    let resolveFirst!: (preview: BotSyncPreview) => void
    let resolveSecond!: (preview: BotSyncPreview) => void
    const fetchPreview = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<BotSyncPreview>((resolve) => {
            resolveFirst = resolve
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<BotSyncPreview>((resolve) => {
            resolveSecond = resolve
          }),
      )
    renderModal(fetchPreview)

    const shell = screen.getByTestId('sync-modal-shell')
    const body = screen.getByTestId('sync-modal-body')
    const footer = screen.getByTestId('sync-modal-footer')
    const previewRegion = screen.getByTestId('sync-preview-region')
    const pushButton = screen.getByRole('button', { name: /push config/i })
    const cancelButton = screen.getByRole('button', { name: /^cancel$/i })

    // Loading state: shell already at its final size, preview reserved.
    expect(screen.getByText(/loading preview/i)).toBeInTheDocument()
    const shellClassWhileLoading = shell.className
    const previewClassWhileLoading = previewRegion.className
    expect(shellClassWhileLoading).toContain('h-[min(90dvh,44rem)]')
    expect(shellClassWhileLoading).toContain('flex-col')
    expect(body.className).toContain('overflow-y-auto')
    expect(body.className).toContain('min-h-0')
    expect(footer.className).toContain('shrink-0')
    expect(previewClassWhileLoading).toContain('h-44')
    expect(previewClassWhileLoading).toContain('overflow-y-auto')
    expect(footer).toContainElement(pushButton)
    expect(footer).toContainElement(cancelButton)
    expect(body).not.toContainElement(pushButton)

    // Loaded state: same shell, diff lines render inside the scroll region.
    await act(async () => {
      resolveFirst(driftedPreview)
    })
    const diffLine = await screen.findByText(/budget_percentage — Paper: 10/)
    expect(shell.className).toBe(shellClassWhileLoading)
    expect(previewRegion.className).toBe(previewClassWhileLoading)
    expect(previewRegion).toContainElement(diffLine)
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)
    expect(screen.getByRole('button', { name: /^cancel$/i })).toBe(cancelButton)

    // Scope-change refetch: shell and controls do not move while evaluating.
    fireEvent.click(screen.getByLabelText(/definition only/i))
    expect(await screen.findByText(/loading preview/i)).toBeInTheDocument()
    expect(shell.className).toBe(shellClassWhileLoading)
    expect(previewRegion.className).toBe(previewClassWhileLoading)
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)

    await act(async () => {
      resolveSecond(driftedPreview)
    })
    await screen.findByText(/budget_percentage — Paper: 10/)
    expect(shell.className).toBe(shellClassWhileLoading)
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)
  })

  it('keeps the same shell size for a one-line in-sync result and a 16-line diff arriving after loading', async () => {
    const inSyncFetch = vi.fn().mockResolvedValue(inSyncPreview)
    const first = renderModal(inSyncFetch)
    await screen.findByText(/twin paper: in sync/i)
    const inSyncShellClass = screen.getByTestId('sync-modal-shell').className
    const inSyncPreviewClass = screen.getByTestId('sync-preview-region').className
    first.unmount()

    let resolvePreview!: (preview: BotSyncPreview) => void
    const driftFetch = vi.fn(
      () =>
        new Promise<BotSyncPreview>((resolve) => {
          resolvePreview = resolve
        }),
    )
    renderModal(driftFetch)
    expect(screen.getByText(/loading preview/i)).toBeInTheDocument()
    expect(screen.getByTestId('sync-modal-shell').className).toBe(inSyncShellClass)

    await act(async () => {
      resolvePreview(driftedPreview)
    })
    const lastDiffLine = await screen.findByText(/\+ WHUF-USDC \(added\)/)
    const previewRegion = screen.getByTestId('sync-preview-region')
    expect(previewRegion).toContainElement(lastDiffLine)
    expect(previewRegion.className).toBe(inSyncPreviewClass)
    expect(screen.getByTestId('sync-modal-shell').className).toBe(inSyncShellClass)
  })

  it('does not refetch or blank the preview when the parent re-renders with a new fetchPreview identity', async () => {
    const firstFetch = vi.fn().mockResolvedValue(driftedPreview)
    const secondFetch = vi.fn().mockResolvedValue(driftedPreview)
    const { rerender } = renderModal(firstFetch)
    await screen.findByText(/budget_percentage — Paper: 10/)
    expect(firstFetch).toHaveBeenCalledTimes(1)

    rerender(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={secondFetch}
      />,
    )
    await settlePreview()
    expect(firstFetch).toHaveBeenCalledTimes(1)
    expect(secondFetch).not.toHaveBeenCalled()
    expect(screen.queryByText(/loading preview/i)).not.toBeInTheDocument()
    expect(screen.getByText(/budget_percentage — Paper: 10/)).toBeInTheDocument()
  })

  it('keeps shell and controls stable while siblings load and when the typed confirm appears', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftedPreview)
    const { rerender } = renderModal(fetchPreview, {
      siblings: [],
      siblingsLoading: true,
    })
    const shell = screen.getByTestId('sync-modal-shell')
    const shellClassWhileLoading = shell.className
    const pushButton = screen.getByRole('button', { name: /push config/i })
    expect(screen.getByText(/loading linked bots/i)).toBeInTheDocument()
    expect(screen.getByTestId('sync-siblings-region').className).toContain(
      'overflow-y-auto',
    )

    rerender(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling, liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
        fetchPreview={fetchPreview}
      />,
    )
    await settlePreview()
    expect(shell.className).toBe(shellClassWhileLoading)
    expect(screen.getByRole('button', { name: /push config/i })).toBe(pushButton)
    // Live target selected by default: typed confirm appears inside the
    // scroll body, footer controls stay mounted in place.
    expect(screen.getByLabelText(/type "grid bot" to confirm/i)).toBeInTheDocument()
    expect(screen.getByTestId('sync-modal-footer')).toContainElement(pushButton)
    expect(screen.getByTestId('sync-modal-body')).not.toContainElement(pushButton)
  })
})
