import { formatPrice, getBaseCurrency } from '../../../components/positions/positionUtils'
import type { ExitProgress } from '../../../services/api'

export const formatCompactBase = (amount: number): string =>
  amount.toLocaleString('en-US', { maximumFractionDigits: 8 })

export const buildExitProgressLabel = (
  progress: ExitProgress,
  productId: string,
): string => {
  const total = progress.sold_base + progress.remaining_base
  const pct = total > 0 ? (progress.sold_base / total) * 100 : 0
  const baseSymbol = getBaseCurrency(productId).symbol
  const sold = formatCompactBase(progress.sold_base)
  const whole = formatCompactBase(total)
  return (
    `${sold} of ${whole} ${baseSymbol} sold (${pct.toFixed(1)}%) - ` +
    `${progress.chunks} ${progress.chunks === 1 ? 'chunk' : 'chunks'} - ` +
    `avg ${formatPrice(progress.avg_price, productId)}`
  )
}
