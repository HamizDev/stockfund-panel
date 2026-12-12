import { useState } from 'react'
import { ArrowRight, LockKeyhole } from 'lucide-react'
import { statuses, type Report, type Result } from './api'
import { HoldoutComparison } from './HoldoutComparison'
import { defensiveRule, displayName, modeLabels, percent, tint } from './presentation'

export const panel = 'rounded-card border border-border bg-surface p-4 md:p-5'
export const button = 'inline-flex items-center justify-center gap-1.5 rounded-btn border border-border px-3 py-2 text-xs hover:border-accent/60 disabled:cursor-not-allowed disabled:opacity-50'

type MetricProps = { result: Result; defensiveMode?: boolean; defensiveCurve?: number[] }

function Curve({ result: r, defensiveMode, defensiveCurve }: MetricProps) {
  const [cursor, setCursor] = useState<number>()
  const index = Math.min(cursor ?? r.days - 1, r.days - 1)
  const defense = defensiveCurve?.length === r.days ? defensiveCurve : undefined
  const values = [...r.curve, ...r.reference, ...(defense ?? []), 0]
  const hi = Math.max(...values) + 0.3, lo = Math.min(...values) - 0.3
  const y = (value: number) => 10 + 170 * (hi - value) / (hi - lo)
  const x = (i: number) => r.days > 1 ? 5 + i * 590 / (r.days - 1) : 300
  const path = (data: number[]) => data.map((p,i) => x(i) + ',' + y(p)).join(' ')
  const strategy = defensiveMode ? '固定防守' : '策略'
  const reference = defensiveMode ? '半仓买入持有' : '同费率买入持有'
  return <div className="mt-4">
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs tabular-nums">
      <span>{r.dates[index]}</span><span className="font-medium text-accent">● {strategy} {percent(r.curve[index])}</span>
      <span className="text-muted">┄ {reference} {percent(r.reference[index])}</span>
      {defense && <span className="text-violet-600 dark:text-violet-400">┄ 固定防守 {percent(defense[index])}</span>}
    </div>
    <div className="mt-3 flex gap-2">
      <div className="flex w-14 shrink-0 flex-col justify-between py-1 text-right font-mono text-[10px] text-muted">
        <span>{hi.toFixed(1)}%</span><span>{((hi+lo)/2).toFixed(1)}%</span><span>{lo.toFixed(1)}%</span>
      </div>
      <div className="relative min-w-0 grow focus-within:ring-1 focus-within:ring-accent/50">
        <svg viewBox="0 0 600 190" preserveAspectRatio="none" className="h-44 w-full" role="img" aria-label={`${strategy}、${reference}${defense ? '与固定防守' : ''}的累计收益曲线`}>
          {[10,52.5,95,137.5,180].map(v => <line key={v} x1="0" x2="600" y1={v} y2={v} stroke="currentColor" opacity=".07" />)}
          <line x1="0" x2="600" y1={y(0)} y2={y(0)} stroke="currentColor" opacity=".22"/>
          <polyline points={path(r.reference)} stroke="#929eaf" strokeWidth="1.6" strokeDasharray="5 4" fill="none" vectorEffect="non-scaling-stroke"/>
          {defense && <polyline points={path(defense)} stroke="currentColor" className="text-violet-600 dark:text-violet-400" strokeWidth="1.6" strokeDasharray="8 3" fill="none" vectorEffect="non-scaling-stroke"/>}
          <polyline points={path(r.curve)} stroke="currentColor" className="text-accent" strokeWidth="2" fill="none" vectorEffect="non-scaling-stroke"/>
          <line x1={x(index)} x2={x(index)} y1="8" y2="184" stroke="currentColor" opacity=".28"/>
          {defense && <circle cx={x(index)} cy={y(defense[index])} r="3.5" fill="currentColor" className="text-violet-600 dark:text-violet-400"/>}
          {[r.reference, r.curve].map((arr,i) => <circle key={i} cx={x(index)} cy={y(arr[index])} r="3.5" fill={i ? 'currentColor' : '#929eaf'} className="text-accent" />)}
        </svg>
        <input aria-label="查看逐日累计收益" type="range" min={0} max={r.days-1} value={index} onChange={e=>setCursor(Number(e.target.value))}
          onPointerMove={e=>{const box=e.currentTarget.getBoundingClientRect();setCursor(Math.max(0,Math.round((e.clientX-box.left)/box.width*(r.days-1))))}}
          className="absolute inset-0 h-full w-full cursor-crosshair opacity-0"/>
      </div>
    </div>
    <div className="ml-16 flex justify-between font-mono text-[11px] text-muted"><span>{r.first}</span><span>{r.last}</span></div>
  </div>
}

function Metrics({ result: r, defensiveMode, defensiveCurve }: MetricProps) {
  return <>
    <div className="mt-4 grid grid-cols-2 gap-2 md:grid-cols-4">
      {([['费用后收益', r.net], [defensiveMode ? '半仓买入持有' : '同费率持有', r.baseline], ['超额收益', r.excess], ['最大回撤', r.drawdown]] as const).map(([label,v]) =>
        <div key={label} className="rounded-lg border border-border/70 bg-elevated/40 p-3">
          <div className="text-xs text-muted">{label}</div><div className={'mt-1 font-mono text-lg font-semibold '+tint(v)}>{percent(v)}</div>
        </div>)}
    </div>
    <Curve result={r} defensiveMode={defensiveMode} defensiveCurve={defensiveCurve}/>
    <div className="mt-4 flex flex-wrap gap-x-4 gap-y-2 border-t border-border/60 pt-3 text-xs text-muted">
      <span>已平仓 {r.pairs} 笔</span><span>盈利占比 {r.win_rate == null ? '—' : r.win_rate.toFixed(1)+'%'}</span><span>佣金及税 ¥{r.fees.toFixed(2)}</span>
      <span>滑点 ¥{r.slippage.toFixed(2)}</span><span>未成交 {r.blocked} 次</span><span>期末持有 {r.open_qty} 股 / 份</span>
    </div>
    <details className="mt-3 text-xs"><summary className="cursor-pointer text-accent">模拟成交明细 · {r.fills.length} 条</summary>
      {r.fills.length ? <div className="mt-2 max-h-64 overflow-auto"><table className="w-full whitespace-nowrap text-left tabular-nums">
      <thead className="text-muted"><tr>{['收盘信号日','成交日','方向','模拟成交价','数量','税费'].map(t=><th className="p-2 font-normal" key={t}>{t}</th>)}</tr></thead>
      <tbody>{r.fills.map(f=><tr key={f.day} className="border-t border-border/60">{[f.signal,f.day,f.side==='buy'?'买入':'卖出',f.price.toFixed(4),f.qty,f.fee.toFixed(2)].map((v,i)=><td className="p-2" key={i}>{v}</td>)}</tr>)}</tbody></table></div>:<p className="py-2 text-muted">区间内没有可执行的信号。</p>}
    </details>
  </>
}

export function Results({ report: r, assetName, onObserve, busy }: { report:Report; assetName?:string; onObserve:()=>void; busy:boolean }) {
  const ev = r.evidence, top = r.trials[0]
  const defensiveMode = r.spec.mode === 'defensive'
  const holdoutTitle = defensiveMode ? '固定防守检验' : top ? `留出检验 · ${top.label} ${top.window} 日` : '留出检验'
  return <div className="min-w-0 space-y-4">
    <section className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2"><div className="min-w-0 flex flex-wrap items-center gap-2"><h2 className="min-w-0 break-words text-base font-semibold text-inherit" title={r.spec.symbol}>{displayName(r.spec.symbol, r.name?.trim() || assetName)}</h2>
        <span className="rounded border border-accent/30 bg-accent/10 px-2 py-0.5 text-xs text-accent">{statuses[r.status]}</span>
        <span className="text-xs text-muted">{r.spec.days} 个交易日 · ¥{r.spec.capital.toLocaleString()} · {modeLabels[r.spec.mode]}</span></div>
        <span className="text-xs text-muted">{r.created.slice(0,16).replace('T',' ')} 北京时间</span></div>
      <p role="status" className={'mt-2 text-sm '+(r.status==='failed'?'text-warning':'')}>{r.message}</p>
      {r.test && <><h3 className="mt-4 flex flex-wrap items-center gap-2 text-sm font-medium"><LockKeyhole size={15} className="text-accent"/>
        {holdoutTitle} <span className="font-normal text-xs text-muted">{r.test.days} 个交易日</span></h3>
        {defensiveMode ? <p className="mt-1 text-xs leading-5 text-muted">{defensiveRule} 固定参数直接检验，与同等半仓预算买入持有比较。</p>
          : top && <p className="mt-1 text-xs leading-5 text-muted">{top.rule}。规则只在研究段排名，留出段以空仓开始。</p>}
        <HoldoutComparison result={r.test} comparison={r.comparison} capital={r.spec.capital} defensiveMode={defensiveMode}/>
        <Metrics result={r.test} defensiveMode={defensiveMode} defensiveCurve={defensiveMode ? undefined : r.comparison?.defensive.curve}/></>}
      {ev && <div className="mt-4 break-words text-xs leading-5 text-muted">
        {ev.source} · 预热 {ev.warmup} 日 · {defensiveMode ? '日线覆盖' : '研究段'} {ev.first} 至 {defensiveMode ? ev.last : ev.train_end}
        {ev.crosscheck_pp != null && <div>扶摇前复权日线日期一致，单日涨跌幅最大偏差 {ev.crosscheck_pp.toFixed(3)} 个百分点</div>}
        {!!ev.splits?.length && <div className="flex flex-wrap gap-x-3">
          <span>已核验拆分</span>
          {ev.splits.map(split => <span key={split.day}>除权日 {split.day} · {split.ratio} 倍</span>)}
        </div>}
        <details><summary className="cursor-pointer">行情指纹与模拟口径</summary>
          <p className="break-all font-mono">SHA-256 {ev.digest}</p>
          <p>引擎 {r.version}。以原始价模拟。{ev.splits && '已核验的拆分在除权日同步换算信号与持有份额。'}未模拟现金分红。收盘信号在次日开盘模拟，按百股取整，科创板股票至少 200 股，每日最多成交一次。零成交量或触及估算的不利涨跌停价时不成交。历史风险警示和除权信息可能不全，未模拟排队和开盘深度。期末持仓按收盘价计值。</p>
        </details>
      </div>}
    </section>
    {!defensiveMode && r.trials.length>0 && <section className={panel}>
      <h2 className="text-sm font-semibold">研究段排名 <span className="ml-2 font-normal text-muted">共 {r.trials.length} 组</span></h2>
      <ol className="mt-3 divide-y divide-border text-xs tabular-nums md:hidden">
        {r.trials.map((t,i)=><li key={t.family+t.window} className="space-y-2 py-3">
          <div className="flex justify-between gap-2 font-medium">
            <span>{t.label} {t.window} 日 {i===0&&r.locked&&<span className="text-accent">· 锁定</span>}</span>
            <span className={tint(t.net)}>{percent(t.net)}</span>
          </div>
          <div className="grid grid-cols-2 gap-1.5 text-muted"><span>超额 {percent(t.excess)}</span><span>回撤 {percent(t.drawdown)}</span>
            <span>完整交易 {t.pairs} 笔</span><span>校正 q 值 {t.q?.toFixed(3)??'—'}</span></div>
        </li>)}
      </ol>
      <div className="mt-3 hidden overflow-x-auto md:block"><table className="w-full whitespace-nowrap text-left text-xs tabular-nums">
        <thead className="text-muted"><tr>{['规则','收益','超额','回撤','完整交易','校正 q 值'].map(v=><th className="p-2 font-normal" key={v}>{v}</th>)}</tr></thead>
        <tbody>{r.trials.map((t,i)=><tr key={t.family+t.window} className={'border-t border-border/60 '+(i===0&&r.locked?'bg-accent/10':'')}>
          <td className="p-2">{t.label} {t.window} 日 {i===0&&r.locked?'· 锁定':''}</td><td className={'p-2 '+tint(t.net)}>{percent(t.net)}</td>
          <td className="p-2">{percent(t.excess)}</td><td className="p-2">{percent(t.drawdown)}</td><td className="p-2">{t.pairs}</td><td className="p-2">{t.q?.toFixed(3)??'—'}</td></tr>)}</tbody>
      </table></div>
      <p className="mt-2 text-xs leading-5 text-muted">候选来自均线趋势、回撤修复和区间突破三类内置规则。有完整交易的组合按费用后收益排序。q 值只校正表内规则。看过数据再选参数或复用留出段会降低结论可信度。</p>
      <details className="mt-3 text-xs"><summary className="cursor-pointer text-accent">查看规则定义</summary>
        {r.trials.map(t=><p key={t.family+t.window} className="mt-2 break-words leading-5">{t.rule}</p>)}</details>
    </section>}
    {r.test && r.status!=='running' && r.status!=='failed' && <section className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-sm font-semibold">锁定后模拟跟踪 · {r.forward?.days??0} / 30 日</h2>
        <button className={button} disabled={busy||r.forward?.days===30} onClick={onObserve}>更新跟踪 <ArrowRight size={14}/></button></div>
      <p className="mt-2 text-xs leading-5 text-muted">从规则锁定后的首个完整交易日开始，按原参数模拟。手动更新，不写入任何交易账户。</p>
      {r.forward_crosscheck_pp != null && <p className="mt-2 text-xs text-muted">跟踪行情已与扶摇核对，单日涨跌幅最大偏差 {r.forward_crosscheck_pp.toFixed(3)} 个百分点。</p>}
      {r.forward && <Metrics result={r.forward} defensiveMode={defensiveMode}/>}
    </section>}
  </div>
}
