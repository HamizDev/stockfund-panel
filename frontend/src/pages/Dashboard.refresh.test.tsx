// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, type DashboardInit } from '@/lib/api'
import { toast } from '@/components/Toast'
import { QK } from '@/lib/queryKeys'
import { Dashboard } from './Dashboard'

const globalMount = vi.hoisted(() => vi.fn())
vi.mock('@/components/Toast', () => ({ toast: vi.fn() }))
vi.mock('@/lib/storage', () => ({ storage: { pageView: { dashboardCn: { get: () => '2026-12-02', set: vi.fn() } } } }))
vi.mock('@/lib/dashboardQueryCache', () => ({ DASHBOARD_QUERY_GC_MS: 60_000, cacheChinaMarketSnapshot: vi.fn(), readChinaMarketSnapshot: vi.fn(), seedDashboardCaches: vi.fn() }))
vi.mock('@/components/dashboard/Primitives', () => ({ SectionTitle: () => null, KpiCell: () => null }))
vi.mock('@/components/dashboard/MarketBoardTabs', () => ({ MarketBoardTabs: () => null }))
vi.mock('@/custom/global_markets/GlobalDashboard', () => ({ default: () => { globalMount(); return null } }))
vi.mock('@/custom/global_markets/GlobalIndustryPanel', () => ({ GlobalIndustryPanel: () => null }))
vi.mock('@/components/DatePicker', () => ({ DatePicker: () => null }))
vi.mock('@/components/DimensionMembersDialog', () => ({ DimensionMembersDialog: () => null }))
vi.mock('@/components/IndexKlineDialog', () => ({ IndexKlineDialog: () => null }))
vi.mock('@/components/SealedBadge', () => ({ SealedBadge: () => null }))
vi.mock('@/components/StockPreviewDialog', () => ({ StockPreviewDialog: () => null }))
vi.mock('@/components/data/SettingsModal', () => ({ SettingsModal: () => null }))
vi.mock('@/components/AdjFactorSyncGate', () => ({ useAdjFactorSyncGate: () => ({ guard: (run: () => void) => run(), dialog: null }) }))
vi.mock('@/components/data/ActiveJobCard', () => ({ STAGE_LABELS: {} }))
vi.mock('@/lib/useSharedQueries', () => ({ useAlertsPreview: () => ({ data: { alerts: [], total: 0 } }), usePipelineJobs: () => ({ data: { active_id: null }, isFetched: true, isFetching: false }), notifyPipelineJobStarted: vi.fn() }))
vi.mock('@/lib/useCustomSignalNames', () => ({ useCustomSignalNames: () => ({ data: {} }) }))
vi.mock('@/lib/usePaperInstrumentNames', () => ({ usePaperInstrumentNames: () => ({ data: { names: {} } }) }))
vi.mock('@/components/stock-table/primitives', () => ({ boardTag: () => null }))

const date = '2026-12-02'
const oldSnapshot = { overview: { as_of: date, quote_status: {}, indices: [], breadth: { total: 1, up: 1, down: 0, flat: 0, up_pct: 100, down_pct: 0, strong_up: 1, strong_down: 0 }, amount: { total: 100, avg: 100 }, boards: [], limit: { limit_up: 0, broken: 0, failed: 0, limit_down: 0, max_boards: 0, tiers: [], sealed_ready: true }, distribution: [], trend: { above_ma5: 1, above_ma20: 1, above_ma60: 1, above_ma5_pct: 100, above_ma20_pct: 100, above_ma60_pct: 100, new_high: 1, new_low: 0 }, activity: { avg_turnover: 1, high_turnover: 0, high_vol_ratio: 0, vol_ratio: 1 }, radar: [], emotion: { score: 55, label: '保留的旧快照' }, top_gainers: [], top_losers: [], turnover_leaders: [], active_leaders: [], concept_rank: { leading: [], lagging: [] }, industry_rank: { leading: [], lagging: [] } }, capabilities: { capabilities: { 'depth5.batch': true } }, settings: { onboarding_completed: true }, preferences: { daily_data_provider: 'tickflow' }, data_sources: { builtin: [], plugins: [], custom: [] }, data_summary: { known: true, daily: { trading_days: 1, earliest_date: date, latest_date: date }, enriched: { trading_days: 1, earliest_date: date, latest_date: date } }, alerts: { alerts: [], total: 0 } } as unknown as DashboardInit
let client: QueryClient
let root: Root
let host: HTMLDivElement

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(QK.dashboardInit(date), oldSnapshot)
  client.setQueryData(QK.dashboardInit(), { marker: '最新日期缓存' })
  client.setQueryData(['overview-market'], { marker: '共享市场缓存' })
  vi.spyOn(api, 'dashboardInit').mockReset()
  vi.spyOn(api, 'refreshCache').mockReset()
  vi.mocked(toast).mockReset()
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); client.clear(); host.remove(); vi.restoreAllMocks() })

it('refreshes only the selected date and preserves the old snapshot after failure', async () => {
  await act(async () => root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client }, createElement(Dashboard)))))
  expect(host.textContent).toContain('保留的旧快照')
  let fail!: (reason: Error) => void
  vi.mocked(api.dashboardInit).mockImplementation((requestedDate?: string) => {
    expect(requestedDate).toBe(date)
    return new Promise((_, reject) => { fail = reject })
  })
  const button = [...host.querySelectorAll('button')].find(item => item.textContent?.includes('刷新'))!
  await act(async () => button.click())
  expect(api.dashboardInit).toHaveBeenCalledTimes(1); expect(api.dashboardInit).toHaveBeenCalledWith(date); expect(button.disabled).toBe(true)
  expect(api.refreshCache).not.toHaveBeenCalled(); expect(client.getQueryState(['overview-market'])?.isInvalidated).toBe(false)
  expect((client.getQueryData(QK.dashboardInit()) as { marker: string }).marker).toBe('最新日期缓存')
  await act(async () => fail(new Error('offline')))
  expect(host.textContent).toContain('保留的旧快照')
  expect(toast).toHaveBeenCalledWith('刷新失败，仍显示最近一次看板数据', 'error')
  expect(client.getQueryData(QK.dashboardInit(date))).toEqual(oldSnapshot)
  expect(globalMount).not.toHaveBeenCalled()
})
