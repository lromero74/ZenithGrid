import { useMemo, useState } from 'react'
import { Eye, Copy, Pencil, Save, Check, Cpu, TrendingUp, BarChart3, Brain, Flame, Bot as BotIcon, ArrowLeft, Rocket } from 'lucide-react'
import { ModalClose } from '../../../components/shared/ModalClose'
import { SAMPLE_BOTS, type SampleBot } from '../data/sampleBots'
import { BotConfigSummary } from './BotConfigSummary'
import { botToFormData } from '../helpers'
import type { Bot } from '../../../types'
import type { BotTemplate } from '../../../services/api'
import type { BotFormData, TradingPair } from '../../../components/bots'

interface QuickStartBotModalProps {
  isOpen: boolean
  onClose: () => void
  bots: Bot[]
  templates: BotTemplate[]
  TRADING_PAIRS: TradingPair[]
  onCopy: (formData: BotFormData) => void
  onEditSample?: (sample: SampleBot) => void
  onSaveAsTemplate: (bot: Bot) => void
  savingTemplateBotId?: number | null
  canWrite?: boolean
  canSaveTemplate?: boolean
}

const STRATEGY_ICONS: Record<string, typeof Cpu> = {
  'bb-recovery': BarChart3,
  'rsi-runner': TrendingUp,
  'ai-autonomous': Brain,
  'macd-crossover': Cpu,
  'speculative-catalyst': Flame,
}

function getStrategyIcon(sampleId: string) {
  const key = Object.keys(STRATEGY_ICONS).find(k => sampleId.startsWith(k))
  return key ? STRATEGY_ICONS[key] : Cpu
}

type ViewingEntry = {
  formData: BotFormData
  pairsLabel: string
}

// Quick-Start Bot Repo: a dedicated, compact catalog of ready-to-use bot
// configs — the user's own bots (saved as templates) plus curated BTC/USD
// samples — with View (inline compact summary) / Copy (opens the full
// create-bot form prefilled) actions. Replaces the old always-visible
// inline "Sample Bots" section and the old "View" flow that reused the full
// (heavy) create/edit form just to preview a read-only config.
export function QuickStartBotModal({
  isOpen,
  onClose,
  bots,
  templates,
  TRADING_PAIRS,
  onCopy,
  onEditSample,
  onSaveAsTemplate,
  savingTemplateBotId = null,
  canWrite = true,
  canSaveTemplate = true,
}: QuickStartBotModalProps) {
  const [viewing, setViewing] = useState<ViewingEntry | null>(null)

  const templateNames = useMemo(() => new Set(templates.map(t => t.name)), [templates])
  const btcBots = SAMPLE_BOTS.filter(b => b.market === 'BTC')
  const usdBots = SAMPLE_BOTS.filter(b => b.market === 'USD')

  if (!isOpen) return null

  const resolvePairs = (sample: SampleBot): string[] => {
    if (sample.selectAllMarket) {
      return TRADING_PAIRS.filter(p => p.group === sample.selectAllMarket).map(p => p.value)
    }
    return sample.formData.product_ids
  }

  const viewSample = (sample: SampleBot) => {
    const pairs = resolvePairs(sample)
    setViewing({
      formData: { ...sample.formData, product_ids: pairs, product_id: pairs[0] || sample.formData.product_id },
      pairsLabel: sample.pairCount === 'all' ? `All ${sample.market} pairs` : `${sample.pairCount} pairs`,
    })
  }

  const copySample = (sample: SampleBot) => {
    const pairs = resolvePairs(sample)
    const fd: BotFormData = {
      ...sample.formData,
      name: `${sample.name} (Copy)`,
      product_ids: pairs,
      product_id: pairs[0] || sample.formData.product_id,
    }
    onCopy(fd)
  }

  const viewBot = (bot: Bot) => {
    const fd = botToFormData(bot)
    setViewing({ formData: fd, pairsLabel: `${fd.product_ids.length} pair${fd.product_ids.length === 1 ? '' : 's'}` })
  }

  const copyBot = (bot: Bot) => {
    const fd = botToFormData(bot)
    onCopy({ ...fd, name: `${bot.name} (Copy)` })
  }

  return (
    <div className="fixed inset-0 modal-viewport bg-black/50 flex items-center justify-center p-1 sm:p-3 z-[60]">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="quick-start-title"
        className="bg-slate-900 rounded-lg w-full max-w-[98vw] sm:max-w-5xl h-[calc(100dvh-1rem)] sm:h-[92dvh] flex flex-col overflow-hidden border border-slate-700"
      >
        {/* Header */}
        <div className="shrink-0 px-3 py-2 sm:px-4 sm:py-3 border-b border-slate-700 flex items-center justify-between">
          <div className="flex items-center space-x-2.5 min-w-0">
            {viewing ? (
              <button
                onClick={() => setViewing(null)}
                className="flex items-center gap-1.5 text-slate-300 hover:text-white transition-colors shrink-0"
              >
                <ArrowLeft className="w-4 h-4" />
                <span className="text-sm">Back</span>
              </button>
            ) : (
              <>
                <Rocket className="w-5 h-5 text-cyan-400 shrink-0" />
                <div className="min-w-0">
                  <h3 id="quick-start-title" className="text-lg font-bold truncate">Quick-Start Bot Repo</h3>
                  <p className="text-xs text-slate-400">Browse, preview, and copy ready-made bot configs</p>
                </div>
              </>
            )}
          </div>
          <ModalClose onClose={onClose} label="Close Quick-Start Bot Repo" />
        </div>

        {/* Body */}
        <div className="min-h-0 flex-1 overflow-y-auto p-3 sm:p-4">
          {viewing ? (
            <BotConfigSummary formData={viewing.formData} pairsLabel={viewing.pairsLabel} />
          ) : (
            <div className="space-y-5">
              {bots.length > 0 && (
                <Section title="My Bots" dotClass="bg-cyan-400" hint={`${bots.length} bot${bots.length === 1 ? '' : 's'} on this account`}>
                  {bots.map(bot => (
                    <MyBotCard
                      key={bot.id}
                      bot={bot}
                      alreadySaved={templateNames.has(bot.name)}
                      saving={savingTemplateBotId === bot.id}
                      onView={viewBot}
                      onCopy={copyBot}
                      onSaveAsTemplate={onSaveAsTemplate}
                      canWrite={canWrite}
                      canSaveTemplate={canSaveTemplate}
                    />
                  ))}
                </Section>
              )}

              <Section title="BTC Market" dotClass="bg-orange-400">
                {btcBots.map(bot => (
                  <SampleCard key={bot.id} bot={bot} onView={viewSample} onCopy={copySample} onEdit={onEditSample} canWrite={canWrite} />
                ))}
              </Section>

              <Section title="USD Market" dotClass="bg-green-400">
                {usdBots.map(bot => (
                  <SampleCard key={bot.id} bot={bot} onView={viewSample} onCopy={copySample} onEdit={onEditSample} canWrite={canWrite} />
                ))}
              </Section>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function Section({ title, dotClass, hint, children }: { title: string; dotClass: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-xs font-medium mb-2 flex items-center gap-1.5 text-slate-300">
        <span className={`inline-block w-2 h-2 rounded-full ${dotClass}`} />
        {title}
        {hint && <span className="text-slate-500">({hint})</span>}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
        {children}
      </div>
    </div>
  )
}

function CardShell({ icon: Icon, iconClass, name, badgeClass, badgeLabel, subLabel, description, children }: {
  icon: typeof Cpu
  iconClass: string
  name: string
  badgeClass: string
  badgeLabel: string
  subLabel: string
  description: string
  children: React.ReactNode
}) {
  return (
    <div className="bg-slate-800 border border-slate-700 rounded-lg p-3 hover:border-slate-500 transition-colors flex flex-col">
      <div className="flex items-start gap-2 mb-2">
        <Icon className={`w-4 h-4 mt-0.5 shrink-0 ${iconClass}`} />
        <div className="flex-1 min-w-0">
          <div className="text-sm font-medium text-white truncate">{name}</div>
          <div className="flex items-center gap-2 mt-0.5">
            <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded ${badgeClass}`}>{badgeLabel}</span>
            <span className="text-[10px] text-slate-500">{subLabel}</span>
          </div>
        </div>
      </div>
      <div className="relative mb-3 group/desc flex-1">
        <p className="text-xs text-slate-400 line-clamp-2 cursor-default">{description}</p>
        <div className="absolute left-0 right-0 top-full mt-1 z-50 hidden group-hover/desc:block">
          <div className="bg-slate-900 border border-slate-600 rounded-lg p-3 shadow-xl shadow-black/40 text-xs text-slate-300 leading-relaxed">
            {description}
          </div>
        </div>
      </div>
      <div className="flex gap-2">{children}</div>
    </div>
  )
}

function SampleCard({ bot, onView, onCopy, onEdit, canWrite }: {
  bot: SampleBot
  onView: (b: SampleBot) => void
  onCopy: (b: SampleBot) => void
  onEdit?: (b: SampleBot) => void
  canWrite: boolean
}) {
  const Icon = getStrategyIcon(bot.id)
  const isBtc = bot.market === 'BTC'
  const pairLabel = bot.pairCount === 'all' ? 'All pairs' : `${bot.pairCount} pairs`

  return (
    <CardShell
      icon={Icon}
      iconClass={isBtc ? 'text-orange-400' : 'text-green-400'}
      name={bot.name}
      badgeClass={isBtc ? 'bg-orange-500/20 text-orange-400' : 'bg-green-500/20 text-green-400'}
      badgeLabel={bot.market}
      subLabel={pairLabel}
      description={bot.description}
    >
      <button
        onClick={() => onView(bot)}
        className="flex-1 flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium text-slate-300 bg-slate-700 hover:bg-slate-600 rounded transition-colors"
      >
        <Eye className="w-3 h-3" />
        View
      </button>
      {canWrite && onEdit && (
        <button
          onClick={() => onEdit(bot)}
          className="flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium text-amber-400 bg-amber-600/20 hover:bg-amber-600/30 border border-amber-600/40 rounded transition-colors"
          title="Edit (admin)"
        >
          <Pencil className="w-3 h-3" />
        </button>
      )}
      {canWrite && (
        <button
          onClick={() => onCopy(bot)}
          className="flex-1 flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium text-blue-400 bg-blue-600/20 hover:bg-blue-600/30 border border-blue-600/40 rounded transition-colors"
        >
          <Copy className="w-3 h-3" />
          Copy
        </button>
      )}
    </CardShell>
  )
}

function MyBotCard({ bot, alreadySaved, saving, onView, onCopy, onSaveAsTemplate, canWrite, canSaveTemplate }: {
  bot: Bot
  alreadySaved: boolean
  saving: boolean
  onView: (b: Bot) => void
  onCopy: (b: Bot) => void
  onSaveAsTemplate: (b: Bot) => void
  canWrite: boolean
  canSaveTemplate: boolean
}) {
  const pairCount = bot.product_ids?.length || (bot.product_id ? 1 : 0)

  return (
    <CardShell
      icon={BotIcon}
      iconClass="text-cyan-400"
      name={bot.name}
      badgeClass="bg-cyan-500/20 text-cyan-400"
      badgeLabel={bot.is_active ? 'RUNNING' : 'STOPPED'}
      subLabel={`${pairCount} pair${pairCount === 1 ? '' : 's'}`}
      description={bot.description || bot.strategy_type}
    >
      <button
        onClick={() => onView(bot)}
        className="flex-1 flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium text-slate-300 bg-slate-700 hover:bg-slate-600 rounded transition-colors"
      >
        <Eye className="w-3 h-3" />
        View
      </button>
      {canWrite && (
        <button
          onClick={() => onCopy(bot)}
          className="flex-1 flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium text-blue-400 bg-blue-600/20 hover:bg-blue-600/30 border border-blue-600/40 rounded transition-colors"
        >
          <Copy className="w-3 h-3" />
          Copy
        </button>
      )}
      {canWrite && canSaveTemplate && (
        <button
          onClick={() => !alreadySaved && !saving && onSaveAsTemplate(bot)}
          disabled={alreadySaved || saving}
          title={alreadySaved ? 'Already saved as a template' : 'Save this bot\'s config as a reusable template'}
          className={`flex items-center justify-center gap-1 px-2 py-1.5 text-xs font-medium rounded border transition-colors ${
            alreadySaved
              ? 'text-green-400 bg-green-600/10 border-green-600/30 cursor-default'
              : 'text-purple-400 bg-purple-600/20 hover:bg-purple-600/30 border-purple-600/40 disabled:opacity-50'
          }`}
        >
          {alreadySaved ? <Check className="w-3 h-3" /> : <Save className="w-3 h-3" />}
        </button>
      )}
    </CardShell>
  )
}
