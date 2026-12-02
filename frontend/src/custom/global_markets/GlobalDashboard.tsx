import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Activity, ArrowUpRight, BarChart3, Gauge, Info, LineChart, RefreshCw } from 'lucide-react'
import { CanvasMarketChart } from '@/components/CanvasMarketChart'
import { MarketBoardTabs } from '@/components/dashboard/MarketBoardTabs'
import { dashboardPanel, KpiCell, SectionTitle } from '@/components/dashboard/Primitives'
import { QK } from '@/lib/queryKeys'
import { storage } from '@/lib/storage'
import { useInstrumentViewCache } from '@/lib/useInstrumentViewCache'
import { DASHBOARD_QUERY_GC_MS, preserveDashboardOverview } from '@/lib/dashboardQueryCache'
import { progressiveLoadingInterval } from '@/lib/progressivePolling'
import { sessionViewportMemory } from '@/lib/canvas-chart/viewportMemory'
import { marketPollingInterval } from './marketPolling'
import { globalMarketClient } from './client'
import { GLOBAL_MARKET_CURRENCIES, GLOBAL_MARKET_TIMEZONES, formatGlobalMarketChange, formatGlobalInstrumentPrice, formatGlobalMarketTime } from './marketFormatters'
import { changeClass, observationStats } from './overviewMetrics'
import { formatGlobalCollectionTime, formatGlobalQuoteTime, quoteCacheLabel, quoteSourceName, selectLatestGlobalQuote } from './quotePresentation'
import type { GlobalMarket, GlobalMarketChartInterval, GlobalMarketOverviewItem, GlobalMarketPageState } from './types'
import type { MarketSnapshotItem } from './types'
import { BroadMarketSummary, CoreTechnicalPanels } from './MarketBreadthPanels'
import { GlobalIndustryPanel } from './GlobalIndustryPanel'
import { MacroReferencePanel } from './MacroReferencePanel'

const defaults = { hk: '^HSI', us: '^GSPC' } as const
const intervals = [['1d', '日K'], ['5m', '5分钟'], ['1m', '1分钟']] as const
const storeKey = (market: GlobalMarket) => market === 'hk' ? 'globalDashboardHk' : 'globalDashboardUs'

function initialSelection(market: GlobalMarket): GlobalMarketPageState {
  const saved = storage.pageView[storeKey(market)].get(null)
  const value = saved && typeof saved === 'object' && !Array.isArray(saved) ? saved as Record<string, unknown> : {}
  return {
    symbol: typeof value.symbol === 'string' && /^[\w.^-]{1,20}$/.test(value.symbol) ? value.symbol : defaults[market],
    interval: intervals.some(([id]) => id === value.interval) ? value.interval as GlobalMarketChartInterval : '1d',
  }
}

function quoteTime(ms: number | null | undefined, market: GlobalMarket, year = false) {
  return formatGlobalQuoteTime(ms, market, year)
}

function valuePrice(price: number | null | undefined, isIndex: boolean, market: GlobalMarket) {
  return formatGlobalInstrumentPrice(price, GLOBAL_MARKET_CURRENCIES[market], isIndex ? 'index' : undefined)
}

function hasPositivePrice(price: number | null | undefined): price is number {
  return typeof price === 'number' && Number.isFinite(price) && price > 0
}

function ObservationList({ title, rows, market, symbol, loading, error, onSelect }: {
  title: string; rows: GlobalMarketOverviewItem[]; market: GlobalMarket; symbol: string;
  loading: boolean; error: boolean; onSelect: (symbol: string) => void
}) {
  const quoteUsable = (item: GlobalMarketOverviewItem) => item.status === 'ok' && !item.stale
    && hasPositivePrice(item.price)
    && typeof item.change_pct === 'number' && Number.isFinite(item.change_pct)
    && typeof item.quote_at_ms === 'number' && Number.isFinite(item.quote_at_ms) && item.quote_at_ms > 0
  const sorted = [...rows].sort((a, b) => Number(quoteUsable(b)) - Number(quoteUsable(a))
    || (quoteUsable(a) && quoteUsable(b) ? (b.change_pct ?? -Infinity) - (a.change_pct ?? -Infinity) : 0))
  return <section className={dashboardPanel}>
    <SectionTitle icon={BarChart3} title={title} hint={`预设 ${rows.length} 只 · 按涨跌幅排列`} />
    <div className="space-y-1">
      {sorted.map((item, index) => <button type="button" key={item.symbol} onClick={() => onSelect(item.symbol)}
        aria-pressed={symbol === item.symbol} className={`grid w-full grid-cols-[1rem_minmax(0,1fr)_auto] items-center gap-2 rounded-lg border px-2 py-2 text-left transition-colors hover:border-accent/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent ${symbol === item.symbol ? 'border-accent/40 bg-accent/10' : 'border-transparent bg-elevated/55'}`}>
        <span className="font-mono text-[10px] text-muted">{index + 1}</span>
        <span className="min-w-0">
          <span className="block truncate text-xs font-medium text-foreground">{item.name}</span>
          <span className="mt-0.5 block text-[10px] text-muted">{item.symbol}</span>
          {item.status === 'loading' && <span className="block text-[10px] text-muted">{item.price == null ? '取数中' : '刷新中 · 旧缓存'}</span>}
          {item.error && <span className="block text-[10px] text-warning">{item.stale ? '旧缓存 · ' : ''}{item.error}</span>}
        </span>
        <span className="text-right font-mono text-xs tabular-nums">
          <span className={`block font-semibold ${changeClass(hasPositivePrice(item.price) ? item.change_pct : null)}`}>{formatGlobalMarketChange(hasPositivePrice(item.price) ? item.change_pct : null)}</span>
          <span className="mt-0.5 block text-[10px] text-muted">{valuePrice(item.price, false, market)}</span>
          <span className="mt-0.5 block text-[9px] text-muted">{quoteTime(item.quote_at_ms, market)}</span>
        </span>
      </button>)}
      {!rows.length && <p className="py-5 text-center text-xs text-muted">{loading ? '正在加载观察列表…' : error ? '观察列表暂不可用，请刷新重试' : '当前没有可用的观察标的'}</p>}
    </div>
  </section>
}

export default function GlobalDashboard({ market }: { market: GlobalMarket }) {
  const [params, setParams] = useSearchParams()
  const requested = params.get('market') === market ? params.get('symbol') : null
  const [selection, setSelection] = useState(() => ({ ...initialSelection(market), ...(requested && /^[\w.^-]{1,20}$/.test(requested) ? { symbol: requested } : {}) }))
  const [picked, setPicked] = useState<MarketSnapshotItem | null>(null)
  const title = market === 'hk' ? '港股' : '美股'
  const timezone = GLOBAL_MARKET_TIMEZONES[market]
  useInstrumentViewCache(`global-dashboard-${market}`, selection.symbol)
  const overview = useQuery({
    queryKey: QK.globalMarketOverview(market),
    queryFn: ({ signal }) => globalMarketClient.overview(market, signal),
    staleTime: 30_000,
    gcTime: DASHBOARD_QUERY_GC_MS,
    structuralSharing: preserveDashboardOverview,
    refetchInterval: query => {
      const data = query.state.data
      const completedItems = data?.items.filter(item => item.status !== 'loading').length ?? 0
      const snapshot = data?.market_snapshot?.data
      const progress = [
        data?.completed_count ?? completedItems,
        data?.items.length ?? 0,
        snapshot?.received ?? 0,
        snapshot?.total_reported ?? 0,
        snapshot?.complete ?? false,
      ].join(':')
      return progressiveLoadingInterval(
        query,
        data?.loading === true || data?.market_snapshot?.loading === true,
        progress,
        marketPollingInterval(market, 'overview'),
      )
    },
    refetchOnWindowFocus: false,
  })
  const chartQuery = useQuery({
    queryKey: QK.globalMarketChart(market, selection.symbol, selection.interval),
    queryFn: ({ signal }) => globalMarketClient.chart(market, selection.symbol, selection.interval, signal),
    staleTime: selection.interval === '1d' ? 15 * 60_000 : 15_000,
    gcTime: DASHBOARD_QUERY_GC_MS,
    meta: { instrumentView: `global-dashboard-${market}`, symbol: selection.symbol },
    refetchInterval: () => marketPollingInterval(market, selection.interval),
    refetchOnWindowFocus: false,
  })
  useEffect(() => storage.pageView[storeKey(market)].set(selection), [selection, market])
  const data = overview.data?.market === market ? overview.data : undefined
  const items = data?.items ?? []
  useEffect(() => {
    if (requested && /^[\w.^-]{1,20}$/.test(requested) && requested !== selection.symbol) setSelection(value => ({ ...value, symbol: requested }))
  }, [requested, selection.symbol])
  const chart = chartQuery.data?.market === market && chartQuery.data.symbol === selection.symbol
    && chartQuery.data.interval === selection.interval ? chartQuery.data : undefined
  const broadRows = data?.market_snapshot?.data ? Object.values(data.market_snapshot.data.ranks).flat() : []
  const overviewSelection = items.find(item => item.symbol === selection.symbol)
  const broadSelection = broadRows.find(item => item.symbol === selection.symbol)
  const pickedSelection = picked?.symbol === selection.symbol ? picked : undefined
  const selected = overviewSelection || broadSelection || pickedSelection
  const isIndex = selected?.kind === 'index' || chart?.kind === 'index' || selection.symbol === defaults[market]
  const name = selected?.name || chart?.name || (selection.symbol === defaults[market] ? (market === 'hk' ? '恒生指数' : '标普500') : selection.symbol)
  const stats = observationStats(items, timezone)
  const stocks = items.filter(item => item.kind === 'stock')
  const etfs = items.filter(item => item.kind === 'etf')
  const fresh = (rows: GlobalMarketOverviewItem[]) => rows.filter(item => item.status === 'ok' && !item.stale
    && hasPositivePrice(item.price)
    && typeof item.quote_at_ms === 'number' && Number.isFinite(item.quote_at_ms) && item.quote_at_ms > 0).length
  const chartQuote = chart ? {
    sourceLabel: 'K线', source: chart.source, price: chart.quote.price, change_pct: chart.quote.change_pct,
    quote_at_ms: chart.quote_at_ms, fetched_at_ms: chart.fetched_at_ms,
    stale: chart.stale, error: chart.error, status: chart.error ? 'error' as const : 'ok' as const, cached: chart.cached,
  } : undefined
  const selectedQuote = selectLatestGlobalQuote([
    overviewSelection && {
      sourceLabel: '观察池', source: overviewSelection.source, price: overviewSelection.price,
      change_pct: overviewSelection.change_pct, quote_at_ms: overviewSelection.quote_at_ms,
      fetched_at_ms: overviewSelection.fetched_at_ms, stale: overviewSelection.stale,
      error: overviewSelection.error, status: overviewSelection.status, refreshing: overviewSelection.refreshing,
    },
    broadSelection && {
      sourceLabel: '覆盖排行', source: broadSelection.source, price: broadSelection.price,
      change_pct: broadSelection.change_pct, quote_at_ms: broadSelection.quote_at_ms,
      fetched_at_ms: broadSelection.fetched_at_ms, stale: broadSelection.stale,
      error: broadSelection.error, status: broadSelection.error ? 'error' as const : 'ok' as const,
    },
    pickedSelection && {
      sourceLabel: '已选排行快照', source: pickedSelection.source, price: pickedSelection.price,
      change_pct: pickedSelection.change_pct, quote_at_ms: pickedSelection.quote_at_ms,
      fetched_at_ms: pickedSelection.fetched_at_ms, stale: pickedSelection.stale,
      error: pickedSelection.error, status: pickedSelection.error ? 'error' as const : 'ok' as const,
    },
    chartQuote,
  ])
  const price = selectedQuote?.price
  const change = selectedQuote?.change_pct
  const choose = (symbol: string) => {
    setSelection(value => ({ ...value, symbol }))
    setParams({ market, symbol }, { replace: true })
    document.getElementById('global-market-chart')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
  }
  const chooseRank = (row: MarketSnapshotItem) => { setPicked(row); choose(row.symbol) }
  const last = chart?.bars.at(-1)

  return <div className="min-h-full bg-base p-1.5">
    <header className="relative mb-1.5 flex flex-wrap items-center justify-between gap-2 rounded-card border border-border bg-gradient-to-r from-surface/90 to-surface/70 px-3 py-1.5 pl-12 md:pl-3">
      <div className="pointer-events-none absolute left-0 top-0 h-full w-1 bg-gradient-to-b from-accent to-accent/20" />
      <div className="flex min-w-0 flex-wrap items-center gap-2"><Gauge className="h-4 w-4 shrink-0 text-accent" /><h1 className="min-w-0 text-[16px] font-semibold text-foreground">{title}看板</h1><span className="shrink-0 rounded bg-elevated px-1.5 py-0.5 text-[10px] text-muted">免费公开行情</span></div>
      <MarketBoardTabs market={market} />
      <div className="flex min-w-0 flex-wrap items-center gap-2 text-[11px] text-muted">
        <span>{overview.isFetching && data ? '后台更新中 · 暂保留上次完整快照' : data?.loading ? `取数中 ${data.completed_count ?? items.filter(item => item.status !== 'loading').length}/${items.length}` : '观察池缓存约60秒 · 排行缓存5分钟'}</span>
        <button type="button" aria-label="刷新看板" title="更新观察池与当前图表；批量排行独立缓存5分钟" disabled={overview.isFetching} onClick={() => { void overview.refetch(); void chartQuery.refetch() }} className="inline-flex min-h-9 items-center gap-1 rounded-btn border border-border bg-elevated px-2 text-secondary hover:text-foreground disabled:opacity-50 sm:min-h-7"><RefreshCw className={`h-3 w-3 ${overview.isFetching ? 'animate-spin' : ''}`} />刷新</button>
        <Link to={`/markets/${market}`} className="inline-flex items-center gap-1 text-accent">{title}分析<ArrowUpRight className="h-3 w-3" /></Link>
      </div>
    </header>

    <div className="mb-1.5 flex min-w-0 items-start gap-2 rounded-card border border-border bg-surface px-2 py-1.5 text-[11px] text-muted"><Info className="mt-0.5 h-3 w-3 shrink-0 text-accent" /><p className="min-w-0 flex-1 break-words">{GLOBAL_MARKET_CURRENCIES[market]} · {timezone} · {market === 'us' ? '报价同时标注纽约与北京时间。' : '报价统一使用香港/北京时间（UTC+8）。'}手动刷新更新观察池与当前图表，排行按自己的缓存周期更新。指数为点位；免费行情可能延迟，覆盖池与观察池均不代表全市场。</p></div>
    {overview.isError && <div role="alert" className="mb-1.5 rounded-card border border-danger/30 bg-danger/10 p-2 text-xs text-danger">看板更新失败：{overview.error instanceof Error ? overview.error.message : '请重试'}{data ? '；保留最近可用数据。' : ''}</div>}
    {overview.isPending && <p role="status" className="mb-1.5 text-xs text-muted">正在加载指数与观察池…</p>}

    <div className={`mb-1.5 grid grid-cols-2 gap-1 ${market === 'us' ? 'xl:grid-cols-4' : ''}`}>
      {items.filter(item => item.kind === 'index').map(item => {
        const indexQuote = item.symbol === selection.symbol && selectedQuote ? selectedQuote : selectLatestGlobalQuote([{
          sourceLabel: '观察池', source: item.source, price: item.price, change_pct: item.change_pct,
          quote_at_ms: item.quote_at_ms, fetched_at_ms: item.fetched_at_ms, stale: item.stale,
          error: item.error, status: item.status, refreshing: item.refreshing,
        }])
        return <button type="button" key={item.symbol} aria-pressed={selection.symbol === item.symbol} onClick={() => choose(item.symbol)} className={`grid min-h-9 min-w-0 grid-cols-[1fr_auto] gap-1 rounded-lg border bg-elevated/45 px-2 py-1.5 text-left hover:border-accent/40 sm:min-h-7 ${selection.symbol === item.symbol ? 'border-accent/50' : 'border-border'}`}>
          <span className="truncate text-xs font-medium text-foreground">{item.name}</span><span className={`font-mono text-xs font-semibold ${changeClass(indexQuote?.change_pct)}`}>{formatGlobalMarketChange(indexQuote?.change_pct)}</span>
          <span className={`font-mono text-[11px] ${changeClass(indexQuote?.change_pct)}`}>{valuePrice(indexQuote?.price, true, market)}</span><span className="text-right text-[9px] text-muted">{indexQuote ? quoteTime(indexQuote.quote_at_ms, market) : item.status === 'loading' ? '取数中' : item.error ? '更新异常' : '报价缺失'}</span>
        </button>
      })}
    </div>

    <GlobalIndustryPanel />
    {market === 'us' && <MacroReferencePanel market="us" />}
    <BroadMarketSummary state={data?.market_snapshot} onSelect={chooseRank} />
    <CoreTechnicalPanels market={market} items={items} onSelect={choose} />
    <div className="mb-1.5 grid grid-cols-2 gap-1.5 lg:grid-cols-4">
      <KpiCell label="观察池涨 / 平 / 跌" value={stats.covered ? <><span className="text-bull">{stats.up}</span><span className="text-muted"> / {stats.flat} / </span><span className="text-bear">{stats.down}</span></> : '—'} sub={`${stats.date ?? (data?.loading ? '等待完整报价日期' : '暂无完整有效报价日')} · 同日覆盖 ${stats.covered}/${stats.total}`} />
      <KpiCell label="核心指数上涨" value={stats.indexCovered ? `${stats.indexUp} / ${stats.indexCovered}` : '—'} sub={`本页 ${stats.indices} 只指数 · 其余未计入`} tone="accent" />
      <KpiCell label="股票报价覆盖" value={`${fresh(stocks)} / ${stocks.length}`} sub="预设股票观察池" />
      <KpiCell label="ETF报价覆盖" value={`${fresh(etfs)} / ${etfs.length}`} sub="预设ETF观察池" tone="accent" />
    </div>

    <div className="grid min-w-0 grid-cols-1 gap-1.5 xl:grid-cols-[minmax(0,1fr)_20rem]">
      <main className="min-w-0 space-y-1.5">
        <section className={`${dashboardPanel} scroll-mt-2`} id="global-market-chart">
          <SectionTitle icon={LineChart} title={`${name} · ${isIndex ? '指数走势' : '行情走势'}`} hint={<span className="font-mono">{selection.symbol}</span>} />
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
            <div className="flex items-baseline gap-3"><span className="font-mono text-lg font-semibold text-foreground">{valuePrice(price, isIndex, market)}</span><span className={`font-mono text-xs ${changeClass(change)}`}>{formatGlobalMarketChange(change)}</span></div>
            <div role="group" aria-label="看板K线周期" className="flex flex-wrap gap-1">{intervals.map(([id, label]) => <button type="button" key={id} aria-pressed={selection.interval === id} onClick={() => setSelection(value => ({ ...value, interval: id }))} className={`min-h-9 rounded-btn border px-2 text-[11px] sm:min-h-7 ${selection.interval === id ? 'border-accent/40 bg-accent/10 text-accent' : 'border-border bg-elevated text-muted hover:text-foreground'}`}>{label}</button>)}</div>
          </div>
          {chartQuery.isPending && <div role="status" className="flex h-[360px] items-center justify-center text-xs text-muted">正在加载{name}K线…</div>}
          {chartQuery.isError && <div role="alert" className="rounded border border-danger/30 bg-danger/10 p-3 text-xs text-danger">图表加载失败：{chartQuery.error instanceof Error ? chartQuery.error.message : '请重试'}</div>}
          {chart && <>
            {(chart.stale || chart.error) && <p role="alert" className="mb-2 text-[11px] text-warning">旧缓存 · {chart.error || '暂未取得新行情'}</p>}
            <CanvasMarketChart viewportMemory={sessionViewportMemory} bars={chart.bars} symbol={selection.symbol} contextKey={`board:${market}:${selection.symbol}:${selection.interval}`} title={intervals.find(([id]) => id === selection.interval)?.[1]} height={360} visibleBars={80} showControls upColor="#C74040" downColor="#2D9B65" formatPrice={value => valuePrice(value, isIndex, market)} formatTime={(time, year) => formatGlobalMarketTime(time, timezone, year)} />
            <div className="mt-1 flex flex-wrap justify-between gap-1 text-[10px] text-muted"><span>图表报价 {quoteTime(chart.quote_at_ms, market, true)} · {quoteSourceName(chartQuote!)} · {quoteCacheLabel(chartQuote!)}</span><span>图表采集 {formatGlobalCollectionTime(chart.fetched_at_ms, true)}</span></div>
          </>}
        </section>
        <div className="grid min-w-0 gap-1.5 lg:grid-cols-2">
          <ObservationList title="股票观察" rows={stocks} market={market} symbol={selection.symbol} loading={data?.loading === true || overview.isPending} error={overview.isError} onSelect={choose} />
          <ObservationList title="ETF观察" rows={etfs} market={market} symbol={selection.symbol} loading={data?.loading === true || overview.isPending} error={overview.isError} onSelect={choose} />
        </div>
      </main>
      <aside className="min-w-0 space-y-1.5">
        <section className={dashboardPanel}>
          <SectionTitle icon={Activity} title="当前标的" hint={isIndex ? '指数 · 点位' : selected?.kind === 'etf' ? 'ETF' : selected?.kind === 'security' ? '上市证券' : '股票'} />
          <p className="mb-2 text-sm font-semibold text-foreground">{name}</p>
          <div className="space-y-1.5 text-[11px] text-muted">
            <p>报价时间 <span className="text-secondary">{quoteTime(selectedQuote?.quote_at_ms, market, true)}</span></p>
            <p>报价来源与状态 <span className="text-secondary">{selectedQuote ? `${selectedQuote.sourceLabel} · ${quoteSourceName(selectedQuote)} · ${quoteCacheLabel(selectedQuote)}` : '暂无有效报价'}</span></p>
            {selectedQuote?.error && <p className="text-warning">{selectedQuote.stale ? '旧缓存 · ' : ''}{selectedQuote.error}</p>}
            <div className="border-t border-border pt-2"><p className="mb-1">最新{intervals.find(([id]) => id === selection.interval)?.[1]}K线</p><div className="grid grid-cols-2 gap-1 rounded bg-elevated/60 p-2">{(['open', 'high', 'low', 'close'] as const).map((field, index) => <p key={field}>{['开', '高', '低', '收'][index]} <span className="font-mono text-secondary">{valuePrice(last?.[field], isIndex, market)}</span></p>)}</div></div>
          </div>
        </section>
        <section className={dashboardPanel}>
          <SectionTitle icon={Info} title="行情与统计口径" />
          <ul className="space-y-2 text-[11px] leading-relaxed text-muted">
            <li>涨跌幅采用源站报告值；缺失时报“—”，不据此补成零涨跌。</li>
            <li>观察池涨跌只计同一报价日、同时有有效价格和涨跌幅的记录；缺项、旧缓存不推进统计日。涨幅排序不代表全市场榜单。</li>
            <li>手动刷新更新观察池与当前图表；排行使用独立缓存。免费源可能延迟、缺失或限流。</li>
            <li>源站OHLC保留拆股处理，未做分红复权。K线可能包含尚未结束的周期。</li>
            <li>{isIndex ? '指数成交量按源站提供值显示，非金额。' : '成交量单位为股，价格按市场币种展示。'}</li>
          </ul>
          {chart?.warnings.filter(warning => warning.includes('跳过')).map(warning => <p key={warning} className="mt-2 text-[11px] text-warning">{warning}</p>)}
          <Link to={`/markets/${market}`} className="mt-3 inline-flex items-center gap-1 text-xs text-accent">搜索更多股票 / ETF · 免费研究入口<ArrowUpRight className="h-3 w-3" /></Link>
        </section>
      </aside>
    </div>
  </div>
}
