import type { GlobalMarket } from './types'

export interface GlobalQuoteCandidate {
  sourceLabel: string
  source?: string
  price: number | null | undefined
  change_pct: number | null | undefined
  quote_at_ms: number | null | undefined
  fetched_at_ms?: number | null
  stale?: boolean
  error?: string | null
  status?: 'loading' | 'ok' | 'error'
  refreshing?: boolean
  cached?: boolean
}

const timeFormatters = new Map<string, Intl.DateTimeFormat>()

function finiteTimestamp(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null
}

function quoteHealth(candidate: GlobalQuoteCandidate) {
  if (candidate.stale || candidate.status === 'error' || candidate.error) return 0
  if (candidate.status === 'loading' || candidate.refreshing) return 1
  return candidate.cached ? 2 : 3
}

/** Select a whole quote record; never combine price/change/time across sources. */
export function selectLatestGlobalQuote(candidates: Array<GlobalQuoteCandidate | null | undefined>): GlobalQuoteCandidate | null {
  const valid = candidates.filter((candidate): candidate is GlobalQuoteCandidate =>
    !!candidate && typeof candidate.price === 'number' && Number.isFinite(candidate.price) && candidate.price > 0,
  )

  valid.sort((a, b) => {
    const quoteAtA = finiteTimestamp(a.quote_at_ms) ?? 0
    const quoteAtB = finiteTimestamp(b.quote_at_ms) ?? 0
    if (quoteAtA !== quoteAtB) return quoteAtB - quoteAtA
    const healthDiff = quoteHealth(b) - quoteHealth(a)
    if (healthDiff !== 0) return healthDiff
    return (finiteTimestamp(b.fetched_at_ms) ?? 0) - (finiteTimestamp(a.fetched_at_ms) ?? 0)
  })

  return valid[0] ?? null
}

function zonedDateTime(ms: number, timezone: string, includeYear: boolean) {
  const key = `${timezone}:${includeYear ? 'year' : 'short'}`
  let formatter = timeFormatters.get(key)
  if (!formatter) {
    formatter = new Intl.DateTimeFormat('en', {
      timeZone: timezone,
      year: includeYear ? 'numeric' : undefined,
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    })
    timeFormatters.set(key, formatter)
  }
  const parts = formatter.formatToParts(ms)
  const part = (type: string) => parts.find(value => value.type === type)?.value
  const date = includeYear ? `${part('year')}-${part('month')}-${part('day')}` : `${part('month')}/${part('day')}`
  return `${date} ${part('hour')}:${part('minute')}`
}

/** Exchange quote time, explicitly labeled in the exchange timezone(s). */
export function formatGlobalQuoteTime(ms: number | null | undefined, market: GlobalMarket, includeYear = false) {
  if (finiteTimestamp(ms) == null) return '报价时间缺失'
  if (market === 'us') {
    return `纽约 ${zonedDateTime(ms!, 'America/New_York', includeYear)} · 北京 ${zonedDateTime(ms!, 'Asia/Shanghai', includeYear)}`
  }
  return `香港/北京 ${zonedDateTime(ms!, 'Asia/Hong_Kong', includeYear)}`
}

export function formatGlobalCollectionTime(ms: number | null | undefined, includeYear = false) {
  if (finiteTimestamp(ms) == null) return '采集时间缺失'
  return `北京时间 ${zonedDateTime(ms!, 'Asia/Shanghai', includeYear)}`
}

export function quoteCacheLabel(candidate: GlobalQuoteCandidate) {
  if (candidate.stale) return '旧缓存'
  if (candidate.status === 'error' || candidate.error) return '更新异常'
  if (candidate.status === 'loading' || candidate.refreshing) return '刷新中 · 沿用该来源报价'
  return candidate.cached ? '接口缓存' : '来源报价'
}

export function quoteSourceName(candidate: GlobalQuoteCandidate) {
  const labels: Record<string, string> = {
    yahoo_public: 'Yahoo公开行情',
    yahoo_screener: 'Yahoo公开筛选池',
    eastmoney_public: '东方财富公开行情',
    sina_hk_public: '新浪港股公开行情',
    'sina_hk_public+tencent_etf': '新浪港股与腾讯ETF行情',
    tencent_hk_etf: '腾讯港股ETF行情',
  }
  return candidate.source ? labels[candidate.source] ?? '其他公开行情源' : '公开行情源未标明'
}
