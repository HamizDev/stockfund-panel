import { describe, expect, it } from 'vitest'
import { marketPollingInterval } from './marketPolling'

const at = Date.parse

describe('global market request cadence', () => {
  it('matches the daily chart cache across both markets', () => {
    expect(marketPollingInterval('hk', '1d', at('2026-12-02T02:00:00Z'))).toBe(900_000)
    expect(marketPollingInterval('us', '1d', at('2026-12-05T02:00:00Z'))).toBe(900_000)
  })

  it('slows HK during lunch and wakes at the afternoon open, including the closing auction', () => {
    expect(marketPollingInterval('hk', '1m', at('2026-12-02T03:59:00Z'))).toBe(30_000)
    expect(marketPollingInterval('hk', '1m', at('2026-12-02T04:00:00Z'))).toBe(300_000)
    expect(marketPollingInterval('hk', '5m', at('2026-12-02T04:59:45Z'))).toBe(15_000)
    expect(marketPollingInterval('hk', 'overview', at('2026-12-02T05:00:00Z'))).toBe(60_000)
    expect(marketPollingInterval('hk', '1m', at('2026-12-02T08:09:00Z'))).toBe(30_000)
    expect(marketPollingInterval('hk', '1m', at('2026-12-02T09:00:00Z'))).toBe(300_000)
  })

  it('follows the New York clock through DST and slows down after hours and on weekends', () => {
    expect(marketPollingInterval('us', '1m', at('2026-07-01T13:30:00Z'))).toBe(30_000)
    expect(marketPollingInterval('us', '1m', at('2026-12-02T13:30:00Z'))).toBe(300_000)
    expect(marketPollingInterval('us', 'overview', at('2026-12-02T14:29:50Z'))).toBe(10_000)
    expect(marketPollingInterval('us', 'overview', at('2026-12-02T14:30:00Z'))).toBe(60_000)
    expect(marketPollingInterval('us', '1m', at('2026-12-02T21:02:00Z'))).toBe(300_000)
    expect(marketPollingInterval('us', '1m', at('2026-12-05T15:00:00Z'))).toBe(300_000)
  })
})
