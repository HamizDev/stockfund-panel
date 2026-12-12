import { request } from '@/lib/api'

export type Spec = {
  symbol: string
  days: number
  capital: number
  mode: 'local' | 'defensive'
  fill: boolean
  check: boolean
  asset?: 'stock' | 'etf'
}
type Performance = {
  net: number
  drawdown: number
  pairs: number
  win_rate: number | null
  fees: number
  slippage: number
  open_qty: number
  blocked: number
}
export type Result = Performance & {
  baseline: number
  excess: number
  first: string
  last: string
  days: number
  dates: string[]
  curve: number[]
  reference: number[]
  fills: Array<{ signal: string; day: string; side: 'buy' | 'sell'; price: number; qty: number; fee: number }>
}
type Trial = Performance & {
  family: string; label: string; window: number; reason: string; rule: string
  excess: number; eligible: boolean; q: number | null; t: number | null
}
export const statuses = { running:'计算中', failed:'未完成', rejected:'淘汰', insufficient:'证据不足', observe:'待观察' }
export type Comparison = {
  defensive: Pick<Performance, 'net' | 'drawdown' | 'pairs' | 'fees' | 'slippage'> & {
    held_days: number
    curve: number[]
  }
  half_hold: number
  held_days: number
}
export type Report = {
  id: string; version: string; created: string; spec: Spec; status: keyof typeof statuses
  name?: string; message: string; trials: Trial[]; test: Result | null; locked?: string; forward?: Result
  comparison?: Comparison
  evidence?: { source: string; first: string; last: string; train_count: number; train_end: string; warmup: number; digest: string; crosscheck_pp: number | null; splits?: Array<{ day: string; ratio: number }> }
  forward_crosscheck_pp?: number
}
type History = {
  items: Array<Pick<Report, 'id'|'created'|'status'|'spec'|'name'> & { mode: Spec['mode']; symbol: string; count: number; net: number | null }>
  damaged: number; active: string | null
}
const base = '/api/custom/quant-lab'
const post = ({symbol, days, capital, mode, fill, check}: Spec) => ({
  method: 'POST', quiet: true, body: JSON.stringify({symbol, days, capital, mode, fill, check}),
})
export const lab = {
  history: () => request<History>(base + '/history', { quiet: true }),
  record: (id: string) => request<Report>(base + '/records/' + encodeURIComponent(id), { quiet: true }),
  run: (spec: Spec) => request<Report>(base + '/run', { ...post(spec), timeoutMs: 120000 }),
  observe: (id: string) => request<Report>(base + '/records/' + encodeURIComponent(id) + '/observe', { method:'POST', quiet:true, timeoutMs:120000 }),
}
