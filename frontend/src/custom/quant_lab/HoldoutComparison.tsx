import type { Comparison, Result } from './api'
import { defensiveRule, percent, tint } from './presentation'

export function HoldoutComparison({ result, comparison, capital, defensiveMode }: {
  result: Result
  comparison?: Comparison
  capital: number
  defensiveMode: boolean
}) {
  const noTrades = comparison ? comparison.held_days === 0 : result.fills.length === 0
  const benchmark = defensiveMode ? '半仓买入持有' : '同费率买入持有'
  const delta = Math.abs(result.excess).toFixed(2)
  const relative = Number(delta) === 0
    ? `与${benchmark}基本持平`
    : `较${benchmark}${result.excess > 0 ? '多' : '少'} ${delta} 个百分点`
  const absolute = result.net === 0 ? '策略收益持平' : `策略${result.net > 0 ? '盈利' : '亏损'} ${Math.abs(result.net).toFixed(2)}%`
  const costs = result.fees + result.slippage
  const costShare = costs / capital * 100
  const defensive = comparison?.defensive

  return <section className="mt-4 rounded-lg border border-border/70 bg-elevated/30 p-3 sm:p-4">
    <h3 className="text-sm font-semibold">收益对照</h3>
    <p className="mt-2 text-xs leading-5 text-muted">
      {noTrades ? `策略全程空仓，未发生成交。同期${benchmark} ${percent(result.baseline)}。` : `${absolute}，${relative}。`}
      {comparison && ` 持仓 ${comparison.held_days} / ${result.days} 日。`}
      {costs > 0 && ` 佣金、税费和滑点共 ¥${costs.toFixed(2)}，占本金 ${costShare.toFixed(2)}%，已计入收益。`}
      {!noTrades && result.net < 0 && costs > 0 && ` 按成交记录加回直接成本，收益约为 ${percent(result.net + costShare)}。`}
    </p>
    {comparison && defensive && !defensiveMode && <>
      <div className="mt-3 grid min-w-0 gap-2 text-xs sm:grid-cols-2">
        <div className="min-w-0 rounded border border-border/70 p-2.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
            <h4>固定防守</h4>
            <span className={'font-mono font-semibold ' + tint(defensive.net)}>{percent(defensive.net)}</span>
          </div>
          <p className="mt-1 leading-5 text-muted">{defensive.held_days === 0 ? '全程空仓 · 无成交' :
            `回撤 ${percent(defensive.drawdown)} · 持仓 ${defensive.held_days} / ${result.days} 日 · 已平仓 ${defensive.pairs} 笔 · 成本 ¥${(defensive.fees + defensive.slippage).toFixed(2)}`}</p>
        </div>
        <div className="min-w-0 rounded border border-border/70 p-2.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
            <h4>半仓买入持有</h4>
            <span className={'font-mono font-semibold ' + tint(comparison.half_hold)}>{percent(comparison.half_hold)}</span>
          </div>
          <p className="mt-1 leading-5 text-muted">同等半仓预算，一次买入后持有</p>
        </div>
      </div>
      <p className="mt-2 text-xs leading-5 text-muted">同一留出段的事后对照，沿用已锁定的策略。防守规则能否延续需要新样本检验。</p>
      <details className="mt-2 text-xs text-muted">
        <summary className="cursor-pointer text-accent">查看固定防守规则</summary>
        <p className="mt-1 leading-5">{defensiveRule}</p>
      </details>
    </>}
  </section>
}
