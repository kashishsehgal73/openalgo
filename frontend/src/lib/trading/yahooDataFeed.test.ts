import { afterEach, describe, expect, it, vi } from 'vitest'
import { YahooDataFeed } from './yahooDataFeed'

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('Yahoo chart history retention', () => {
  it.each([
    ['1m', '2026-12-02'],
    ['15m', '2026-10-10'],
    ['30m', '2026-10-10'],
    ['1h', '2024-12-09'],
    ['D', '2020-01-01'],
  ])('keeps %s requests within Yahoo retention after IST date rounding', async (interval, start) => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-08T07:15:00Z'))
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(JSON.stringify({ status: 'success', data: [] })))
    const feed = new YahooDataFeed({ apiKey: 'test', baseUrl: '', fetchImpl })
    await feed.getBars({
      symbol: 'BHEL',
      exchange: 'NSE',
      interval,
      from: Date.UTC(2020, 0, 1) / 1000,
      to: Date.now() / 1000,
    })
    const body = JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))
    expect(body.start_date).toBe(start)
    expect(body.end_date).toBe('2026-12-08')
  })

  it('ends backfill at the retention boundary without requesting unavailable history', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-08T07:15:00Z'))
    const fetchImpl = vi.fn<typeof fetch>()
    const feed = new YahooDataFeed({ apiKey: 'test', baseUrl: '', fetchImpl })
    const bars = await feed.getBars({
      symbol: 'BHEL',
      exchange: 'NSE',
      interval: '15m',
      from: Date.UTC(2026, 8, 1) / 1000,
      to: Date.UTC(2026, 9, 9) / 1000,
    })
    expect(bars).toEqual([])
    expect(fetchImpl).not.toHaveBeenCalled()
  })
})
