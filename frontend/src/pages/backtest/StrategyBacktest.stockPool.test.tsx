// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { api, type StrategyDetail } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { storage } from '@/lib/storage'
import { StrategyBacktest } from './StrategyBacktest'

const detail: StrategyDetail = {
  id: 'test-etf', name: '测试策略', description: '', tags: [], source: 'builtin',
  execution_backend: 'polars_expr', asset_types: ['etf'], timeframes: ['daily'], version: '1',
  basic_filter: {}, params: [], params_defaults: {}, scoring: {}, scoring_directions: {},
  entry_signals: [], exit_signals: [], minute_exit_trigger_supported_signals: [],
  stop_loss: null, take_profit: null, trailing_stop: null, trailing_take_profit_activate: null,
  trailing_take_profit_drawdown: null, max_hold_days: null, order_by: '', descending: true, limit: 20,
}

it('loads legacy stock-pool labels in one batch and falls back to the stored code', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const network = vi.fn(() => Promise.reject(new Error('Unexpected network request')))
  vi.stubGlobal('fetch', network)
  const names = vi.spyOn(api, 'instrumentNames').mockResolvedValue({
    names: { '000001.SZ': '平安银行', '510300.SH': '沪深300ETF' },
  })
  localStorage.setItem('strategy-backtest-last', JSON.stringify({
    selectedStrategy: detail.id, assetType: 'etf', symbols: '510300.SH,000001.SZ,510500.SH',
  }))
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } })
  client.setQueryData(QK.strategyDetail(detail.id), detail)
  client.setQueryData(QK.screenerStrategies('etf', 'all'), { presets: [detail] })
  client.setQueryData(QK.capabilities, {})
  client.setQueryData(QK.dataStatus, { etf_enriched: { earliest_date: '2025-01-01' } })
  client.setQueryData(QK.customSignals, { signals: [] })
  client.setQueryData(QK.factorColumns, { columns: [] })
  client.setQueryData(QK.factorLibrary('all'), { factors: [] })
  client.setQueryData(QK.watchlist, { symbols: [] })
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  const button = (label: string) => [...host.querySelectorAll('button')]
    .find(element => element.textContent?.includes(label))!

  try {
    await act(async () => root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><StrategyBacktest /></MemoryRouter>
      </QueryClientProvider>,
    ))
    await act(async () => button('策略设置').click())
    await act(async () => button('回测范围').click())
    expect(names).toHaveBeenCalledTimes(1)
    expect(names.mock.calls[0]?.[0]).toEqual(['000001.SZ', '510300.SH', '510500.SH'])
    await vi.waitFor(async () => {
      await act(async () => {})
      expect(host.textContent).toContain('沪深300ETF')
    })
    expect(host.querySelector('[title="000001.SZ"]')?.textContent).toBe('平安银行')
    expect(host.querySelector('[title="510300.SH"]')?.textContent).toBe('沪深300ETF')
    expect(host.querySelector('[title="510500.SH"]')?.textContent).toBe('510500.SH')
    expect(storage.strategyBacktestLast.get(null)?.symbols).toBe('510300.SH,000001.SZ,510500.SH')
    expect(network).not.toHaveBeenCalled()
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
    storage.strategyBacktestLast.remove()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
