import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { PaperReplay, PaperReplayCase } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PaperReplayPanel } from './PaperReplayPanel'

const scenario: PaperReplayCase = {
  initial_cash: 5000, max_positions: 1, signal_at: '2026-12-11T10:01:00+08:00',
  sample_at: '2026-12-11T10:02:00+08:00', qty: 1000, assumed_fill_price: 4,
  buy_fee: 5, cost: 4005, remaining_cash: 995, close_price: 4.1,
  close_position_value: 4100, close_floating_pnl: 95, available_same_day: 0,
}

it.each([
  ['沪深300ETF', '沪深300ETF'],
  ['', '510300.SH'],
])('shows the replay instrument in both views for name %j', (name, label) => {
  const report: PaperReplay = {
    id: 'test-replay', title: '历史回放测试', date: '2026-12-11', symbol: '510300.SH', name,
    basis: 'historical_minute_approx', read_only: true, source_name: '分钟数据',
    source_response_sha256: '', commission_pct: 0.0002, min_commission: 5, slippage_bps: 1,
    raw_close: 4.1, primary: [scenario], alternatives: [scenario], limitations: [],
  }
  const client = new QueryClient()
  client.setQueryData(QK.paperReplays, { replays: [report], errors: [] })

  const html = renderToStaticMarkup(
    <QueryClientProvider client={client}><PaperReplayPanel /></QueryClientProvider>,
  )

  expect(html).toContain(`${label} · 1,000 份`)
  expect(html).toContain(`研究买入 · ${label}`)
  expect([...html.matchAll(/title="510300\.SH"/g)]).toHaveLength(2)
  if (name) expect(html).not.toContain('>510300.SH')
})
