import { describe, expect, it } from 'vitest'
import { formatGlobalCollectionTime, formatGlobalQuoteTime, quoteCacheLabel, quoteSourceName, selectLatestGlobalQuote } from './quotePresentation'

const at = (value: string) => Date.parse(value)

describe('global market quote presentation', () => {
  it('chooses the newest usable quote as one source record and ignores incomplete later rows', () => {
    const older = {
      sourceLabel: '排行覆盖池', source: 'yahoo_screener', price: 100, change_pct: 0.02,
      quote_at_ms: at('2026-12-02T14:00:00Z'), fetched_at_ms: at('2026-12-02T14:01:00Z'),
      status: 'ok' as const, stale: false, error: null,
    }
    const newer = {
      sourceLabel: 'K线', source: 'yahoo_public', price: 101, change_pct: null,
      quote_at_ms: at('2026-12-02T14:30:00Z'), fetched_at_ms: at('2026-12-02T14:31:00Z'),
      status: 'ok' as const, stale: false, error: null, cached: true,
    }
    const invalidLatest = {
      sourceLabel: '观察池', price: null, change_pct: 0.04,
      quote_at_ms: at('2026-12-02T15:00:00Z'), status: 'error' as const, stale: true, error: '限流',
    }

    const quote = selectLatestGlobalQuote([older, newer, invalidLatest])

    expect(quote).toEqual(newer)
    expect(quote?.change_pct).toBeNull()
    expect(quote?.cached).toBe(true)
    expect(quoteCacheLabel(quote!)).toBe('接口缓存')
    expect(quoteSourceName(quote!)).toBe('Yahoo公开行情')
  })

  it('retains stale metadata for the only usable fallback and rejects invalid prices', () => {
    const stale = {
      sourceLabel: '观察池', price: 99, change_pct: -0.01,
      quote_at_ms: at('2026-12-01T20:00:00Z'), status: 'error' as const, stale: true, error: '刷新失败',
    }
    expect(selectLatestGlobalQuote([stale])).toBe(stale)
    expect(quoteCacheLabel(stale)).toBe('旧缓存')
    expect(selectLatestGlobalQuote([
      { ...stale, price: null },
      { ...stale, price: Number.NaN },
      { ...stale, price: 0 },
    ])).toBeNull()
  })

  it('prefers a timestamped quote over an otherwise newer local fetch with missing source time', () => {
    const timestamped = { sourceLabel: 'K线', price: 100, change_pct: 0, quote_at_ms: at('2026-12-02T14:00:00Z'), fetched_at_ms: 1 }
    const noQuoteTime = { sourceLabel: '观察池', price: 101, change_pct: 0.01, quote_at_ms: null, fetched_at_ms: at('2026-12-02T15:00:00Z') }
    expect(selectLatestGlobalQuote([noQuoteTime, timestamped])).toBe(timestamped)
    expect(selectLatestGlobalQuote([noQuoteTime])?.quote_at_ms).toBeNull()
  })

  it('shows both New York and Beijing quote dates, while HK uses the shared UTC+8 time', () => {
    const ms = at('2026-12-02T14:30:00Z')
    expect(formatGlobalQuoteTime(ms, 'us', true)).toContain('纽约 2026-12-02 09:30 · 北京 2026-12-02 22:30')
    expect(formatGlobalQuoteTime(ms, 'hk', true)).toContain('香港/北京 2026-12-02 22:30')
    expect(formatGlobalCollectionTime(ms, true)).toBe('北京时间 2026-12-02 22:30')
    expect(formatGlobalQuoteTime(null, 'us')).toBe('报价时间缺失')
  })

  it('does not repeat the display source as if it were a provider name when the source is absent', () => {
    expect(quoteSourceName({ sourceLabel: 'K线', price: 1, change_pct: null, quote_at_ms: null }))
      .toBe('公开行情源未标明')
  })
})
