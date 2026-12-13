import { afterEach, describe, expect, test, vi } from 'vitest'
import { api } from './api'
import { fetchPublicCandles } from './publicCandles'

vi.mock('./api', () => ({ api: { get: vi.fn() } }))
const get = vi.mocked(api.get)
const params = { product_id: 'BTC-USD', granularity: 'ONE_MINUTE', limit: 1000 }
const response = { data: { candles: [] } }

afterEach(() => { get.mockReset() })

describe('public candle requests', () => {
  test('twenty concurrent views share one read and the next refresh reads again', async () => {
    get.mockResolvedValue(response)
    const requests = Array.from({ length: 20 }, () =>
      fetchPublicCandles({ ...params }, new AbortController().signal))
    expect(await Promise.all(requests)).toEqual(Array(20).fill(response.data))
    expect(get).toHaveBeenCalledTimes(1)
    await fetchPublicCandles(params, new AbortController().signal)
    expect(get).toHaveBeenCalledTimes(2)
  })

  test('never combines different symbols, timeframes or history depths', async () => {
    get.mockResolvedValue(response)
    await Promise.all([params, { ...params, product_id: 'ETH-USD' },
      { ...params, granularity: 'ONE_DAY' }, { ...params, limit: 200 }]
      .map(query => fetchPublicCandles(query, new AbortController().signal)))
    expect(get).toHaveBeenCalledTimes(4)
  })

  test('one aborted view leaves the other reader active', async () => {
    get.mockResolvedValue(response)
    const a = new AbortController()
    const first = fetchPublicCandles(params, a.signal)
    const other = fetchPublicCandles(params, new AbortController().signal)
    a.abort()
    expect(get.mock.calls[0][1]?.signal?.aborted).toBe(false)
    await expect(first).rejects.toMatchObject({ name: 'AbortError' })
    await expect(other).resolves.toEqual(response.data)
  })

  test('last cancellation frees the slot even before transport settles', async () => {
    get.mockReturnValueOnce(new Promise(() => {})).mockResolvedValue(response)
    const a = new AbortController()
    const first = fetchPublicCandles(params, a.signal)
    a.abort()
    await expect(first).rejects.toMatchObject({ name: 'AbortError' })
    expect(get.mock.calls[0][1]?.signal?.aborted).toBe(true)
    await expect(fetchPublicCandles(params, a.signal)).rejects.toMatchObject({ name: 'AbortError' })
    await fetchPublicCandles(params, new AbortController().signal)
    expect(get).toHaveBeenCalledTimes(2)
  })

  test('a shared rejection is delivered once per reader without automatic retries', async () => {
    get.mockRejectedValueOnce(new Error('busy')).mockResolvedValue(response)
    const signal = new AbortController().signal
    const reads = [fetchPublicCandles(params, signal), fetchPublicCandles(params, signal)]
    await Promise.all(reads.map(read => expect(read).rejects.toThrow('busy')))
    expect(get).toHaveBeenCalledTimes(1)
    await fetchPublicCandles(params, signal)
    expect(get).toHaveBeenCalledTimes(2)
  })
})
