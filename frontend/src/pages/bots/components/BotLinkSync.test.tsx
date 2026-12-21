import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import {
  clearCachedDeltas,
  getCachedDelta,
  setCachedDelta,
} from '../../../components/shared/syncPreviewDelta'
import type { Bot } from '../../../types'
import type { Account } from '../../../contexts/AccountContext'
import {
  isLiveAccount,
  linkedAccountNames,
  linkTooltipText,
  defaultSyncTargetIds,
  syncRequiresTypedConfirm,
  syncSiblingsFromBots,
} from './botLinkUtils'
import { BotLinkBadge, LinkBotModal, SyncBotsModal } from './BotLinkModals'
import { BotListItem } from './BotListItem'

vi.mock('../../../contexts/NotificationContext', () => ({
  useNotifications: () => ({ addToast: vi.fn() }),
}))
vi.mock('../../../contexts/ConfirmContext', () => ({
  useConfirm: () => vi.fn(),
}))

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
const otherPaperAcc = {
  id: 3,
  name: 'Second Paper',
  is_active: true,
  is_paper_trading: true,
} as Account
const accounts = [paperAcc, liveAcc, otherPaperAcc]

const baseBot = {
  id: 10,
  name: 'Grid Bot',
  account_id: 1,
  link_group_id: 'grp-1',
  linked_account_ids: [1, 2],
  in_sync: true,
} as Bot

describe('botLinkUtils', () => {
  it('treats paper accounts as not live and live accounts as live', () => {
    expect(isLiveAccount(accounts, 1)).toBe(false)
    expect(isLiveAccount(accounts, 2)).toBe(true)
  })

  it('treats an unknown account as live (fail closed)', () => {
    expect(isLiveAccount(accounts, 999)).toBe(true)
  })

  it('resolves linked account names by id', () => {
    expect(linkedAccountNames(baseBot, accounts)).toEqual([
      'Paper',
      'Coinbase Live',
    ])
  })

  it('builds an in-sync tooltip naming accounts', () => {
    expect(linkTooltipText(baseBot, accounts)).toBe(
      'In sync with Paper, Coinbase Live',
    )
  })

  it('builds an out-of-sync tooltip naming accounts', () => {
    const bot = { ...baseBot, in_sync: false } as Bot
    expect(linkTooltipText(bot, accounts)).toBe(
      'Out of sync with Paper, Coinbase Live',
    )
  })

  it('returns null tooltip for an unlinked bot', () => {
    const bot = { ...baseBot, link_group_id: null, linked_account_ids: [] } as Bot
    expect(linkTooltipText(bot, accounts)).toBeNull()
  })

  it('defaults sync targets to all siblings', () => {
    const siblings = [{ id: 11 }, { id: 12 }] as Bot[]
    expect(defaultSyncTargetIds(siblings)).toEqual([11, 12])
  })

  it('requires typed confirm when a selected target is live', () => {
    const siblings = [
      { id: 11, account_id: 1 },
      { id: 12, account_id: 2 },
    ] as Bot[]
    expect(syncRequiresTypedConfirm(siblings, [11, 12], accounts)).toBe(true)
    expect(syncRequiresTypedConfirm(siblings, [11], accounts)).toBe(false)
  })

  it('requires typed confirm for paper->live direction', () => {
    const siblings = [{ id: 12, account_id: 2 }] as Bot[]
    expect(syncRequiresTypedConfirm(siblings, [12], accounts)).toBe(true)
  })

  it('uses standard confirm for live->paper direction', () => {
    const liveBot = { ...baseBot, account_id: 2 } as Bot
    void liveBot
    const siblings = [{ id: 11, account_id: 1 }] as Bot[]
    expect(syncRequiresTypedConfirm(siblings, [11], accounts)).toBe(false)
  })
})

describe('BotLinkBadge', () => {
  it('hover tooltip shows names and in-sync drift state', () => {
    render(<BotLinkBadge bot={baseBot} accounts={accounts} />)
    const badge = screen.getByTestId('bot-link-badge')
    expect(badge).toHaveAttribute(
      'title',
      'In sync with Paper, Coinbase Live',
    )
  })

  it('is yellow when out of sync and normal color when in sync', () => {
    const { rerender } = render(<BotLinkBadge bot={baseBot} accounts={accounts} />)
    expect(screen.getByTestId('bot-link-badge')).toHaveClass('text-slate-400')
    const outOfSync = { ...baseBot, in_sync: false } as Bot
    rerender(<BotLinkBadge bot={outOfSync} accounts={accounts} />)
    const badge = screen.getByTestId('bot-link-badge')
    expect(badge).toHaveClass('text-yellow-400')
    expect(badge).toHaveAttribute(
      'title',
      'Out of sync with Paper, Coinbase Live',
    )
  })

  it('renders nothing for an unlinked bot', () => {
    const bot = { ...baseBot, link_group_id: null, linked_account_ids: [] } as Bot
    const { container } = render(<BotLinkBadge bot={bot} accounts={accounts} />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('delta cache invalidation', () => {
  beforeEach(() => {
    clearCachedDeltas()
  })

  it('hover serves the cached delta without refetching', () => {
    setCachedDelta('bot:10', 'stale drift')
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <BotLinkBadge
        bot={{ ...baseBot, in_sync: false } as Bot}
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('bot-link-badge'))
    expect(fetchPreview).not.toHaveBeenCalled()
    expect(screen.getByTestId('bot-link-badge')).toHaveAttribute(
      'title',
      'stale drift',
    )
  })

  it('hover refetches after the cache is cleared', async () => {
    setCachedDelta('bot:10', 'stale drift')
    clearCachedDeltas()
    expect(getCachedDelta('bot:10')).toBeUndefined()
    const fetchPreview = vi.fn().mockResolvedValue({})
    render(
      <BotLinkBadge
        bot={{ ...baseBot, in_sync: false } as Bot}
        fetchPreview={fetchPreview}
        accounts={accounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('bot-link-badge'))
    await waitFor(() => {
      expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    })
  })
})

describe('LinkBotModal', () => {
  it('requires a live-risk ack checkbox when the target is live', () => {
    const onSubmit = vi.fn()
    render(
      <LinkBotModal
        isOpen
        bot={baseBot}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    fireEvent.change(screen.getByLabelText(/target account/i), {
      target: { value: '2' },
    })
    expect(
      screen.getByLabelText(/copies config to a live account/i),
    ).toBeInTheDocument()
    // Blocked until the ack checkbox is ticked.
    expect(screen.getByRole('button', { name: /link bot/i })).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/copies config to a live account/i))
    expect(screen.getByRole('button', { name: /link bot/i })).not.toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /link bot/i }))
    expect(onSubmit).toHaveBeenCalledWith(2, true)
  })

  it('needs no ack checkbox when the target is paper', () => {
    const onSubmit = vi.fn()
    render(
      <LinkBotModal
        isOpen
        bot={baseBot}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    fireEvent.change(screen.getByLabelText(/target account/i), {
      target: { value: '3' },
    })
    expect(
      screen.queryByLabelText(/copies config to a live account/i),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /link bot/i }))
    expect(onSubmit).toHaveBeenCalledWith(3, false)
  })
})

describe('SyncBotsModal', () => {
  const liveSibling = { id: 12, name: 'Twin Live', account_id: 2 } as Bot
  const paperSibling = { id: 11, name: 'Twin Paper', account_id: 1 } as Bot

  it('states push direction and defaults to all siblings', () => {
    render(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[paperSibling, liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
      />,
    )
    expect(screen.getByText(/this bot → chosen siblings/i)).toBeInTheDocument()
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(boxes.length).toBe(2)
    expect(boxes.every((b) => b.checked)).toBe(true)
  })

  it('paper->live requires typing the bot name to confirm', () => {
    const onSubmit = vi.fn()
    render(
      <SyncBotsModal
        isOpen
        bot={baseBot}
        siblings={[liveSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    const confirmBtn = screen.getByRole('button', { name: /push config/i })
    expect(confirmBtn).toBeDisabled()
    // Typing the wrong name keeps the push blocked.
    fireEvent.change(screen.getByLabelText(/type "grid bot" to confirm/i), {
      target: { value: 'Wrong' },
    })
    expect(confirmBtn).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/type "grid bot" to confirm/i), {
      target: { value: 'Grid Bot' },
    })
    expect(confirmBtn).not.toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(onSubmit).toHaveBeenCalledWith([12], true, 'all')
  })

  it('live->paper uses a standard confirm without typing', () => {
    const onSubmit = vi.fn()
    const liveBot = { ...baseBot, account_id: 2 } as Bot
    render(
      <SyncBotsModal
        isOpen
        bot={liveBot}
        siblings={[paperSibling]}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    )
    expect(
      screen.queryByLabelText(/type "grid bot" to confirm/i),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /push config/i }))
    expect(onSubmit).toHaveBeenCalledWith([11], false, 'all')
  })
})

describe('BotLinkBadge labeled hover', () => {
  const paperTradingAcc = {
    id: 1,
    name: 'Paper Trading',
    is_active: true,
    is_paper_trading: true,
  } as Account
  const mainAcc = {
    id: 2,
    name: 'Main',
    is_active: true,
    is_paper_trading: true,
  } as Account
  const hoverAccounts = [paperTradingAcc, mainAcc]
  const driftedBot = {
    id: 10,
    name: 'Grid Bot',
    account_id: 1,
    link_group_id: 'grp-1',
    linked_account_ids: [1, 2],
    in_sync: false,
  } as Bot
  const driftEntry = {
    in_sync: false,
    field_diffs: [{ field: 'check_interval_seconds', source: 300, target: 600 }],
    added_pairs: [],
    removed_pairs: [],
    sibling_account_id: 2,
    sibling_account_name: 'Main',
  }
  const driftPreview = { 11: driftEntry }

  beforeEach(() => {
    clearCachedDeltas()
  })

  it('test_hover_field_diff_labels_both_account_ends', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftPreview)
    render(
      <BotLinkBadge
        bot={driftedBot}
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('bot-link-badge'))
    await waitFor(() => {
      expect(screen.getByTestId('bot-link-badge')).toHaveAttribute(
        'title',
        'check_interval_seconds — Paper Trading: 300, Main: 600',
      )
    })
  })

  it('test_hover_field_diff_omits_direction_arrow', async () => {
    const fetchPreview = vi.fn().mockResolvedValue(driftPreview)
    render(
      <BotLinkBadge
        bot={driftedBot}
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('bot-link-badge'))
    await waitFor(() => {
      expect(fetchPreview).toHaveBeenCalledWith(10, 'all')
    })
    const title =
      screen.getByTestId('bot-link-badge').getAttribute('title') ?? ''
    expect(title).not.toContain('→')
  })

  it('test_hover_missing_account_falls_back_to_account_label', async () => {
    const missingPreview = {
      11: {
        ...driftEntry,
        sibling_account_id: 99,
        sibling_account_name: 'Account 99',
      },
    }
    const fetchPreview = vi.fn().mockResolvedValue(missingPreview)
    render(
      <BotLinkBadge
        bot={driftedBot}
        fetchPreview={fetchPreview}
        accounts={hoverAccounts}
      />,
    )
    fireEvent.mouseEnter(screen.getByTestId('bot-link-badge'))
    await waitFor(() => {
      expect(screen.getByTestId('bot-link-badge')).toHaveAttribute(
        'title',
        'check_interval_seconds — Paper Trading: 300, Account 99: 600',
      )
    })
  })
})

describe('cross-account linked sync (paper source, main-account twin)', () => {
  const paperSource = {
    id: 10,
    name: 'MACD (USDC) (Paper)',
    account_id: 1,
    link_group_id: 'grp-1',
    linked_account_ids: [1, 2],
    in_sync: false,
  } as Bot
  const mainTwin = {
    id: 12,
    name: 'MACD (USDC)',
    account_id: 2,
    link_group_id: 'grp-1',
    linked_account_ids: [1, 2],
    in_sync: false,
  } as Bot
  const otherGroupBot = {
    id: 13,
    name: 'Other Group Bot',
    account_id: 2,
    link_group_id: 'grp-2',
  } as Bot

  it('test_sync_siblings_cross_account_pair_found_in_all_bots', () => {
    // The bots page list is scoped to the selected account, so the
    // main-account twin never co-occurs with the paper source there.
    const accountScoped = [paperSource]
    expect(syncSiblingsFromBots(paperSource, accountScoped)).toEqual([])
    const allBots = [paperSource, mainTwin, otherGroupBot]
    expect(syncSiblingsFromBots(paperSource, allBots)).toEqual([mainTwin])
    expect(syncSiblingsFromBots(mainTwin, allBots)).toEqual([paperSource])
  })

  it('test_sync_siblings_unlinked_bot_has_none', () => {
    const unlinked = { ...paperSource, link_group_id: null } as Bot
    expect(syncSiblingsFromBots(unlinked, [unlinked, mainTwin])).toEqual([])
  })

  it('test_sync_modal_cross_account_preview_and_push_enabled', async () => {
    const onSubmit = vi.fn()
    const fetchPreview = vi.fn().mockResolvedValue({
      12: {
        in_sync: false,
        field_diffs: [
          { field: 'budget_percentage', source: 54.25, target: 59.47 },
          {
            field: 'strategy_config',
            source: { max_concurrent_deals: 50, delist_risk: true },
            target: { max_concurrent_deals: 20, delist_risk: false },
          },
          {
            field: 'product_ids',
            source: ['A-USD', 'B-USD', 'C-USD', 'D-USD'],
            target: ['A-USD', 'B-USD', 'C-USD'],
          },
        ],
        added_pairs: ['D-USD'],
        removed_pairs: [],
        sibling_account_id: 2,
        sibling_account_name: 'Coinbase Live',
      },
    })
    render(
      <SyncBotsModal
        isOpen
        bot={paperSource}
        siblings={syncSiblingsFromBots(paperSource, [paperSource, mainTwin])}
        accounts={accounts}
        onClose={() => {}}
        onSubmit={onSubmit}
        fetchPreview={fetchPreview}
      />,
    )
    expect(screen.queryByText(/no linked siblings yet/i)).not.toBeInTheDocument()
    expect(screen.getAllByText(/MACD \(USDC\)/).length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(screen.getByText(/budget_percentage/)).toBeInTheDocument()
    })
    const previewText = document.body.textContent ?? ''
    expect(previewText).toContain('max_concurrent_deals')
    expect(previewText).not.toContain('[object Object]')
    // Live target: typed confirmation gates the push, then it submits.
    const confirmBtn = screen.getByRole('button', { name: /push config/i })
    expect(confirmBtn).toBeDisabled()
    fireEvent.change(
      screen.getByLabelText(/type "MACD \(USDC\) \(Paper\)" to confirm/i),
      { target: { value: 'MACD (USDC) (Paper)' } },
    )
    expect(confirmBtn).not.toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(onSubmit).toHaveBeenCalledWith([12], true, 'all')
  })

  it('test_sync_modal_loading_siblings_not_reported_as_none', () => {
    render(
      <SyncBotsModal
        isOpen
        bot={paperSource}
        siblings={[]}
        siblingsLoading
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
      />,
    )
    expect(screen.getByText(/loading linked bots/i)).toBeInTheDocument()
    expect(screen.queryByText(/no linked siblings yet/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /push config/i })).toBeDisabled()
  })

  it('test_sync_modal_sibling_load_error_not_reported_as_none', () => {
    render(
      <SyncBotsModal
        isOpen
        bot={paperSource}
        siblings={[]}
        siblingsError
        accounts={accounts}
        onClose={() => {}}
        onSubmit={() => {}}
      />,
    )
    expect(screen.getByText(/could not load linked bots/i)).toBeInTheDocument()
    expect(screen.queryByText(/no linked siblings yet/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /push config/i })).toBeDisabled()
  })
})

describe('BotListItem link menu gates', () => {
  const mutation = () => ({ mutate: vi.fn(), isPending: false }) as never
  const renderItem = (canWrite: boolean, bot: Bot) =>
    render(
      <table>
        <tbody>
          <BotListItem
            bot={bot}
            strategies={[]}
            handleOpenEdit={() => {}}
            handleDelete={() => {}}
            startBot={mutation()}
            stopBot={mutation()}
            cloneBot={mutation()}
            copyToAccount={mutation()}
            accounts={accounts}
            forceRunBot={mutation()}
            cancelAllPositions={mutation()}
            sellAllPositions={mutation()}
            openMenuId={bot.id}
            setOpenMenuId={() => {}}
            setAiLogsBotId={() => {}}
            setIndicatorLogsBotId={() => {}}
            setScannerLogsBotId={() => {}}
            canWrite={canWrite}
            onLinkBot={() => {}}
            onSyncBot={() => {}}
            onUnlinkBot={() => {}}
          />
        </tbody>
      </table>,
    )

  it('test_menu_linked_bot_writer_sees_sync_and_unlink', async () => {
    renderItem(true, baseBot)
    expect(await screen.findByText('Sync to Linked…')).toBeInTheDocument()
    expect(screen.getByText('Unlink')).toBeInTheDocument()
  })

  it('test_menu_readonly_user_sees_no_link_actions', async () => {
    renderItem(false, baseBot)
    expect(await screen.findByText('View Bot')).toBeInTheDocument()
    expect(screen.queryByText('Sync to Linked…')).not.toBeInTheDocument()
    expect(screen.queryByText('Unlink')).not.toBeInTheDocument()
    expect(screen.queryByText('Link to Account…')).not.toBeInTheDocument()
  })

  it('test_menu_unlinked_bot_sees_no_sync_or_unlink', async () => {
    const unlinked = { ...baseBot, link_group_id: null, linked_account_ids: [] } as Bot
    renderItem(true, unlinked)
    expect(await screen.findByText('Link to Account…')).toBeInTheDocument()
    expect(screen.queryByText('Sync to Linked…')).not.toBeInTheDocument()
    expect(screen.queryByText('Unlink')).not.toBeInTheDocument()
  })
})
