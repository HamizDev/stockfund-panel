import { GLOBAL_MARKET_TIMEZONES } from './marketFormatters'
import type { GlobalMarket, GlobalMarketChartInterval } from './types'

const MINUTE = 60_000
const quietInterval = 5 * MINUTE
const clocks = new Map<GlobalMarket, Intl.DateTimeFormat>()

/** Client request cadence for ordinary sessions. Only timestamped quotes establish the data date. */
export function marketPollingInterval(
  market: GlobalMarket,
  view: 'overview' | GlobalMarketChartInterval,
  now = Date.now(),
): number {
  if (view === '1d') return 15 * MINUTE

  let clock = clocks.get(market)
  if (!clock) {
    clock = new Intl.DateTimeFormat('en-US', {
      timeZone: GLOBAL_MARKET_TIMEZONES[market],
      weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    })
    clocks.set(market, clock)
  }
  const parts = Object.fromEntries(clock.formatToParts(now).map(({ type, value }) => [type, value]))
  if (parts.weekday === 'Sat' || parts.weekday === 'Sun') return quietInterval

  const minute = Number(parts.hour) * 60 + Number(parts.minute)
  const open = 9 * 60 + 30
  const close = market === 'hk' ? 16 * 60 + 10 : 16 * 60
  const lunch = market === 'hk' && minute >= 12 * 60 && minute < 13 * 60
  if (minute >= open && minute <= close && !lunch) return view === 'overview' ? MINUTE : 30_000

  // If a quiet-period poll falls just before the open, wake again at the opening minute.
  const nextOpen = lunch ? 13 * 60 : open
  if (minute < nextOpen) return Math.min(quietInterval, (nextOpen - minute) * MINUTE - now % MINUTE)
  return quietInterval
}
