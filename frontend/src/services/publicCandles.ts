import { api } from './api'
import type { CandleData } from '../utils/indicators/types'

type Query = { product_id: string, granularity: string, limit: number }
type History = { candles: CandleData[], product_id?: string }

// Only public OHLCV is shared. Never retain completed data or position overlays.
type Read = { controller: AbortController, result: Promise<History>, readers: number }
const pending = new Map<string, Read>()

export async function fetchPublicCandles(params: Query, signal: AbortSignal): Promise<History> {
  signal.throwIfAborted()
  const key = JSON.stringify([params.product_id, params.granularity, params.limit])
  let read = pending.get(key)
  if (!read) {
    const controller = new AbortController()
    const result = api.get<History>('/candles', { params, signal: controller.signal })
      .then(response => response.data)
      .finally(() => {
        if (pending.get(key)?.controller === controller) pending.delete(key)
      })
    read = { controller, result, readers: 0 }
    pending.set(key, read)
  }

  const shared = read
  shared.readers++
  return new Promise<History>((resolve, reject) => {
    const releaseReader = () => {
      if (--shared.readers === 0 && pending.get(key) === shared) {
        pending.delete(key)
        shared.controller.abort()
      }
      reject(signal.reason)
    }
    signal.addEventListener('abort', releaseReader, { once: true })
    shared.result.then(resolve, reject).finally(() => {
      signal.removeEventListener('abort', releaseReader)
    })
  })
}
