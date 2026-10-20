import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown } from 'lucide-react'
import { formatDateTime } from '../../../utils/dateFormat'
import {
  formatBaseAmount,
  formatPrice,
  formatQuoteAmount,
} from '../../../components/positions/positionUtils'
import { buildExitProgressLabel } from './exitProgressLabel'
import { positionsApi, type ExitProgress, type LadderStep } from '../../../services/api'
import type { Position, Trade } from '../../../types'

interface ExitProgressBlockProps {
  position: Position
  progress: ExitProgress
  trades?: Trade[]
}

const STEP_STATUS_STYLE: Record<LadderStep['status'], string> = {
  placed: 'text-amber-300',
  filled: 'text-emerald-400',
  cancelled: 'text-slate-500',
}

const STEP_STATUS_LABEL: Record<LadderStep['status'], string> = {
  placed: 'Placed',
  filled: 'Filled',
  cancelled: 'Cancelled',
}

function LimitStepsTable({ steps, productId }: { steps: LadderStep[]; productId: string }) {
  const totalBase = steps.reduce((sum, step) => sum + step.base_size, 0)
  return (
    <div className="mt-3 overflow-x-auto">
      <p className="text-xs font-semibold text-slate-300 mb-1">Limit steps</p>
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-slate-500">
            <th className="py-1 pr-3 font-medium">Price</th>
            <th className="py-1 pr-3 font-medium">Qty</th>
            <th className="py-1 font-medium">Status</th>
          </tr>
        </thead>
        <tbody>
          {steps.map((step, i) => (
            <tr key={`${step.price}-${i}`} className="border-t border-slate-700/50 text-slate-300">
              <td className="py-1 pr-3 font-mono">{formatPrice(step.price, productId)}</td>
              <td className="py-1 pr-3 font-mono">
                {formatBaseAmount(step.base_size, productId)}
                {totalBase > 0 && (
                  <span className="text-slate-500"> ({((step.base_size / totalBase) * 100).toFixed(0)}%)</span>
                )}
              </td>
              <td className={`py-1 font-semibold ${STEP_STATUS_STYLE[step.status]}`}>
                {STEP_STATUS_LABEL[step.status]}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function ExitProgressBlock({ position, progress, trades }: ExitProgressBlockProps) {
  const [expanded, setExpanded] = useState(false)
  const productId = position.product_id || 'ETH-BTC'

  const total = progress.sold_base + progress.remaining_base
  const pct = total > 0 ? (progress.sold_base / total) * 100 : 0

  const propChunks = (trades ?? []).filter(
    (t) => t.position_id === position.id && t.trade_type === 'partial_sell',
  )
  const { data: fetchedTrades, isLoading: isLoadingChunks } = useQuery({
    queryKey: ['exit-progress-chunks', position.id],
    queryFn: () => positionsApi.getTrades(position.id),
    enabled: expanded && propChunks.length === 0,
    staleTime: 15000,
    refetchOnWindowFocus: false,
  })
  const chunks = propChunks.length > 0
    ? [...propChunks].sort((a, b) => +new Date(a.timestamp) - +new Date(b.timestamp))
    : [...(fetchedTrades ?? [])]
        .filter((t) => t.trade_type === 'partial_sell')
        .sort((a, b) => +new Date(a.timestamp) - +new Date(b.timestamp))

  return (
    <div className="mt-3 px-4">
      <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3">
        <div className="flex items-center gap-2">
          <span className="bg-amber-500/20 text-amber-300 px-2 py-0.5 rounded text-[10px] font-semibold">
            Sale in progress
          </span>
        </div>
        <div className="mt-2 flex items-center justify-between text-xs mb-1">
          <span className="text-slate-300">{buildExitProgressLabel(progress, productId)}</span>
        </div>
        <div
          className="w-full bg-slate-700 rounded-full h-2"
          role="progressbar"
          aria-valuenow={Number(pct.toFixed(1))}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div
            className="bg-amber-500 h-2 rounded-full transition-all"
            style={{ width: `${Math.min(pct, 100)}%` }}
          />
        </div>
        {(progress.ladder_steps?.length ?? 0) > 0 && (
          <LimitStepsTable steps={progress.ladder_steps ?? []} productId={productId} />
        )}
        {progress.chunks > 0 && (
          <button
            className="mt-2 flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200 transition-colors"
            onClick={(e) => {
              e.stopPropagation()
              setExpanded((v) => !v)
            }}
            aria-expanded={expanded}
          >
            <ChevronDown size={12} className={`transition-transform ${expanded ? 'rotate-180' : ''}`} />
            {expanded ? 'Hide chunks' : `View chunks (${progress.chunks})`}
          </button>
        )}
        {progress.chunks > 0 && expanded && (
          <div className="mt-2 overflow-x-auto">
            {isLoadingChunks && propChunks.length === 0 ? (
              <p className="text-xs text-slate-400 py-2">Loading chunks...</p>
            ) : chunks.length > 0 ? (
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-slate-500">
                    <th className="py-1 pr-3 font-medium">Time</th>
                    <th className="py-1 pr-3 font-medium">Amount</th>
                    <th className="py-1 pr-3 font-medium">Price</th>
                    <th className="py-1 font-medium">Total</th>
                  </tr>
                </thead>
                <tbody>
                  {chunks.map((chunk) => (
                    <tr key={chunk.id} className="border-t border-slate-700/50 text-slate-300">
                      <td className="py-1 pr-3 whitespace-nowrap">{formatDateTime(chunk.timestamp)}</td>
                      <td className="py-1 pr-3 font-mono">{formatBaseAmount(chunk.base_amount, productId)}</td>
                      <td className="py-1 pr-3 font-mono">{formatPrice(chunk.price, productId)}</td>
                      <td className="py-1 font-mono">{formatQuoteAmount(chunk.quote_amount, productId)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="text-xs text-slate-400 py-2">No chunk detail yet — it loads from trade history.</p>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
