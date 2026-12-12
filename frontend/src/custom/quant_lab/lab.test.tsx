// @vitest-environment jsdom
import { notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { lab, type Report, type Spec } from './api'
import { Results } from './Results'
import LabPage from './LabPage'

const request = vi.hoisted(() => vi.fn().mockResolvedValue({}))
vi.mock('@/lib/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/api')>()), request,
}))

const spec: Spec = { symbol: '510300.SH', asset: 'etf', days: 240, capital: 10000, fill: false, check: true, mode: 'local' }

describe('quant lab contracts', () => {
  beforeEach(() => { request.mockClear() })

  it('keeps asset classification server-side and only posts the strict experiment fields', async () => {
    await lab.run(spec)
    expect(request).toHaveBeenCalledTimes(1)
    for (const [, init] of request.mock.calls) {
      expect(JSON.parse(init.body)).toEqual({
        symbol: '510300.SH', days: 240, capital: 10000, fill: false, check: true, mode: 'local',
      })
    }
  })

  it('does not present missing evidence as zero performance or offer observation', () => {
    const report: Report = {
      id: 'test', status: 'failed', spec, version: 'daily-1', created: '2026-01-15T16:00',
      trials: [], message: 'incomplete evidence', test: null,
    }
    const html = renderToStaticMarkup(<Results report={report} busy={false} onObserve={vi.fn()}/>)
    expect(html).toContain('incomplete evidence')
    expect(html).not.toMatch(/<svg|<button|0\.00%/)
  })

  it('labels checked splits with the ex-date and conversion ratio', () => {
    const html = renderToStaticMarkup(<Results report={{
      ...report,
      evidence: {
        source: '腾讯日线', first: '2025-01-02', last: '2026-01-14', train_end: '2025-09-10',
        train_count: 168, warmup: 40, digest: 'abc', crosscheck_pp: null,
        splits: [{ day: '2025-08-11', ratio: 2.5 }],
      },
    }} busy={false} onObserve={vi.fn()}/>)
    expect(html).toContain('2025-08-11')
    expect(html).toContain('2.5 倍')
  })

  it('explains a losing holdout against matched benchmarks and shows the name', () => {
    const html = renderToStaticMarkup(<Results report={{
      ...report, name: '沪深300ETF',
      test: { ...report.test!, net: -12, baseline: -10, excess: -2, fees: 200, slippage: 50 },
      comparison,
    }} busy={false} onObserve={vi.fn()}/>)
    expect(html).toContain('title="510300.SH">沪深300ETF')
    expect(html).toContain('策略亏损 12.00%')
    expect(html).toContain('少 2.00 个百分点')
    expect(html).toContain('¥250.00')
    expect(html).toContain('占本金 2.50%')
    expect(html).toContain('收益约为 -9.50%')
    expect(html).toContain('持仓 2 / 2 日')
    expect(html).toContain('半仓买入持有')
    expect(html).toContain('-5.00%')
    expect(html).toContain('全程空仓')
    expect(html).toContain('事后对照')
  })

  it('shows a standalone defensive result once and without ranking it', () => {
    const html = renderToStaticMarkup(<Results report={{
      ...report, spec: { ...spec, mode: 'defensive' },
      test: { ...report.test!, net: 0, pairs: 0, open_qty: 0, fees: 0, slippage: 0 },
      comparison: { ...comparison, held_days: 0 },
    }} busy={false} onObserve={vi.fn()}/>)
    expect(html).toContain('固定防守检验')
    expect(html).toContain('5 日均线高于 20 日均线')
    expect(html).toContain('全程空仓')
    expect(html).toContain('半仓买入持有')
    expect(html).not.toContain('研究段排名')
    expect(html).not.toContain('┄ 固定防守')
    expect(html).not.toContain('策略盈利')
  })

})

const report: Report = {
  id: 'test', status: 'observe', spec, version: 'daily-2', created: '2026-01-15T16:00',
  trials: [], message: '留出检验完成',
  test: {
    net: 5, drawdown: -3, pairs: 10, win_rate: 60, fees: 25, slippage: 10, open_qty: 100, blocked: 0,
    baseline: 2, excess: 3, first: '2025-12-30', last: '2026-01-14', days: 2,
    dates: ['2025-12-30', '2026-01-14'], curve: [0, 5], reference: [0, 2], fills: [],
  },
}
const comparison = {
  defensive: { net: 0, drawdown: 0, pairs: 0, held_days: 0, fees: 0, slippage: 0, curve: [0, 0] },
  half_hold: -5,
  held_days: 2,
}
describe('quant lab name resolution', () => {
  const base = '/api/custom/quant-lab'
  let container: HTMLDivElement
  let root: Root
  let client: QueryClient

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    notifyManager.setNotifyFunction(callback => { act(callback) })
    request.mockReset()
    container = document.createElement('div')
    document.body.append(container)
    root = createRoot(container)
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  })

  afterEach(() => {
    act(() => root.unmount())
    container.remove()
    client.clear()
    notifyManager.setNotifyFunction(callback => { callback() })
    vi.unstubAllGlobals()
  })

  const buttonByText = (label: string) => Array.from(container.querySelectorAll('button')).find(
    button => button.textContent?.includes(label),
  )
  async function showHistory(records: Report[]) {
    request.mockImplementation(path => {
      if (path === `${base}/history`) return Promise.resolve({
        items: records.map(selected => ({
          id: selected.id, created: selected.created, spec: selected.spec, status: selected.status,
          mode: selected.spec.mode, symbol: selected.spec.symbol, count: selected.trials.length, net: selected.test?.net ?? null,
          name: selected.name,
        })),
        active: null, damaged: 0,
      })
      const selected = records.find(record => path === `${base}/records/${record.id}`)
      if (selected) return Promise.resolve(selected)
      return Promise.reject(new Error(`unexpected endpoint ${path}`))
    })
    await act(async () => root.render(<QueryClientProvider client={client}>
      <MemoryRouter future={{v7_startTransition: true, v7_relativeSplatPath: true}}><LabPage/></MemoryRouter>
    </QueryClientProvider>))
  }

  it('shows names in the record list and current selection without leaking across assets', async () => {
    const named = { ...report, name: '沪深300ETF' }
    const unnamed: Report = {
      ...report, id: 'unnamed', message: '次条实验完成', spec: { ...spec, symbol: '600000.SH', asset: 'stock' },
    }
    await showHistory([named, unnamed])
    await vi.waitFor(() => expect(buttonByText('沪深300ETF')).toBeTruthy())
    expect(buttonByText('510300.SH')).toBeUndefined()
    expect(buttonByText('沪深300ETF')?.querySelector('[title="510300.SH"]')?.textContent).toBe('沪深300ETF')
    await act(async () => buttonByText('沪深300ETF')?.click())
    await vi.waitFor(() => expect(container.querySelectorAll('[title="510300.SH"]')).toHaveLength(3))
    expect(container.textContent).not.toContain('510300.SH')
    await act(async () => buttonByText('600000.SH')?.click())
    await vi.waitFor(() => expect(container.textContent).toContain(unnamed.message))
    expect(container.querySelectorAll('[title="510300.SH"]')).toHaveLength(1)
  })

  it('submits the fixed defensive mode as an independent experiment', async () => {
    await showHistory([{ ...report, name: '沪深300ETF' }])
    await vi.waitFor(() => expect(buttonByText('沪深300ETF')).toBeTruthy())
    await act(async () => buttonByText('沪深300ETF')?.click())
    await vi.waitFor(() => expect(container.textContent).toContain(report.message))
    const mode = container.querySelector<HTMLSelectElement>('select:has(option[value="defensive"])')!
    await act(async () => {
      mode.value = 'defensive'
      mode.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(buttonByText('开始研究')?.disabled).toBe(false)
    request.mockImplementationOnce(() => Promise.resolve({
      ...report, id: 'defensive', spec: { ...spec, mode: 'defensive' }, message: '固定规则计算完成',
    }))
    await act(async () => buttonByText('开始研究')?.click())
    await vi.waitFor(() => expect(request.mock.calls.some(([path]) => path === `${base}/run`)).toBe(true))
    const [, init] = request.mock.calls.find(([path]) => path === `${base}/run`)!
    expect(JSON.parse(init.body)).toEqual({
      symbol: spec.symbol, capital: spec.capital, days: spec.days, mode: 'defensive', fill: false, check: true,
    })
  })
})
