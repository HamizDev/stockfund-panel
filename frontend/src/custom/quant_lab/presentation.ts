import type { Spec } from './api'

export const modeLabels: Record<Spec['mode'], string> = { local: '本地规则', defensive: '固定防守' }
export const displayName = (symbol: string, name?: string) => name?.trim() || symbol
export const percent = (value: number | null) => value == null ? '—' : (value > 0 ? '+' : '') + value.toFixed(2) + '%'
export const tint = (value: number) => value > 0 ? 'text-red-400' : value < 0 ? 'text-emerald-500' : ''

export const defensiveRule = '当 5 日均线高于 20 日均线、20 日均线高于 5 日前且收盘高于 20 日均线时，次日开盘用最多一半可用资金（含买入佣金）模拟买入。收盘跌至 20 日均线或以下时，次日开盘模拟退出。'
