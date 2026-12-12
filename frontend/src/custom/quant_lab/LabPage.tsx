import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, FlaskConical, History, Loader2, Play, RefreshCw, ShieldCheck } from 'lucide-react'
import { PageHeader } from '@/components/PageHeader'
import { StockFinancialSearch } from '@/components/financials/StockFinancialSearch'
import { RESEARCH_QUERY_KEYS as keys } from '@/lib/queryKeys'
import { panel, Results } from './Results'
import { lab, statuses, type Report, type Spec } from './api'
import { defensiveRule, displayName, modeLabels, percent, tint } from './presentation'

const input = 'mt-1 h-10 w-full rounded-btn border border-border bg-elevated px-3 text-sm text-foreground'
const start: Spec = {symbol:'', days:240, capital:10000, mode:'local', fill:true, check:false}
function errorText(err: unknown) { return err instanceof Error ? err.message : '请求未完成，请重试' }

function Guide({ defensiveMode }: { defensiveMode: boolean }) {
  const stages=[
    ['核对日线','按交易日逐日检查价格和成交量。缺数据时暂停计算。'],
    defensiveMode ? ['固定参数','按预设均线条件和半仓预算模拟，费用和滑点计入收益。']
      : ['研究与排名','前 70% 用于比较规则，手续费和滑点计入收益。'],
    defensiveMode ? ['留出检验','在后 30% 检验固定防守，对照同等预算买入持有。']
      : ['锁定与检验','只用第一名跑后 30%。之后可跟踪 30 个新交易日。'],
  ]
  return <section className={panel}>
    <div className="flex items-center gap-2 text-sm font-semibold"><FlaskConical size={17} className="text-accent"/>新建一次策略实验</div>
    <ol className="mt-5 grid gap-3 md:grid-cols-3">{stages.map(([title,description])=>
      <li key={title} className="rounded-lg border border-border/70 bg-elevated/30 p-4">
        <h3 className="mb-1 text-sm font-semibold">{title}</h3><p className="text-xs leading-5 text-muted">{description}</p>
      </li>)}</ol>
    {!defensiveMode && <div className="mt-5 border-t border-border pt-4">
      <p className="text-sm font-medium">内置日线规则</p>
      <p className="mt-1 text-xs leading-5 text-muted">内置规则按固定参数组合比较。回测由本地引擎执行，收盘生成信号，下一交易日开盘模拟成交。</p>
      <div className="mt-2 divide-y divide-border/70 text-xs">{[['均线趋势','收盘高于均线时持有，回落至均线或以下时退出。'],['回撤修复','收盘低于均线 2% 时进入，回到均线时退出。'],['区间突破','收盘突破此前最高收盘价时进入，跌破均线时退出。']].map(([title,description])=>
        <p key={title} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-3"><b>{title}</b><span className="text-muted">{description}</span></p>)}</div>
    </div>}
  </section>
}

export default function LabPage() {
  const [spec, setSpec] = useState<Spec>(start)
  const [name, setName] = useState('')
  const [term,setTerm] = useState('')
  const [id,setId] = useState('')
  const client = useQueryClient()
  const history = useQuery({queryKey:keys.experiments, queryFn:lab.history, retry:false,
    refetchInterval: q=>q.state.data?.active ? 3500 : false})
  const record = useQuery({queryKey:keys.experiment(id), queryFn:()=>lab.record(id),enabled:!!id, retry:false,
    refetchInterval:q=>q.state.data?.status==='running'?3500:false})
  const onSuccess = (report: Report) => {
    client.setQueryData(keys.experiment(report.id),report)
    setId(report.id)
  }
  const onSettled = () => { void client.invalidateQueries({queryKey:keys.experiments}) }
  const run = useMutation({mutationFn:lab.run,retry:false,onSuccess,onSettled})
  const observe = useMutation({mutationFn:lab.observe,retry:false,onSuccess,onSettled})
  const busy = run.isPending || observe.isPending
  const active = !!history.data?.active
  const current = id && record.data?.id === id ? record.data : undefined
  const selectedName = (current?.spec.symbol === spec.symbol && current.name?.trim()) || name
  const update = (changes: Partial<Spec>) => {
    if (changes.symbol === undefined && selectedName !== name) setName(selectedName)
    setSpec(old=>({...old, ...changes}));setId('');run.reset();observe.reset()
  }
  const fault = run.error || observe.error || (id && record.error)
  const invalid = !Number.isInteger(spec.capital) || spec.capital < 1000 || spec.capital > 1000000
  const title = '量化研究中心'
  return <><PageHeader title={title} subtitle="日线实验 · 历史留出检验 · 锁定后跟踪"
    right={<span className="inline-flex items-center gap-1.5 text-xs text-muted"><ShieldCheck size={15}/>研究专用，不下单</span>}/>
    <main className="mx-auto max-w-[1550px] space-y-4 p-3 md:p-5">
      <section className={panel}>
        <div className="grid min-w-0 gap-4 sm:grid-cols-2 xl:grid-cols-[minmax(235px,1.6fr)_1fr_1fr_1.5fr_auto]">
          <div className="min-w-0">
            <div className="mb-1 text-xs text-muted">研究标的</div>
            {spec.symbol ? <div className="flex min-h-10 items-center justify-between gap-2 rounded-btn border border-accent/40 bg-accent/5 px-3">
              <span className="min-w-0 break-words text-sm" title={spec.symbol}>{displayName(spec.symbol, selectedName)}</span>
              <button className="shrink-0 text-xs text-accent" disabled={busy} onClick={()=>{setName('');setTerm('');update({symbol:'',asset:undefined,check:false})}}>更换</button>
            </div> : <StockFinancialSearch assetTypes="stock,etf" value={term} onValueChange={setTerm} placeholder="输入股票或 ETF 代码 / 名称"
              onSelect={(symbol,display,asset)=>{setName(display);update({symbol,asset:asset==='etf'?'etf':'stock',check:false})}}/>}
          </div>
          <label className="text-xs text-muted">检验窗口<select className={input} value={spec.days} disabled={busy} onChange={e=>update({days:Number(e.target.value)})}>
            {[120,240,480].map(n=><option key={n} value={n}>{n} 个交易日</option>)}</select></label>
          <label className="text-xs text-muted">模拟本金（元）<input type="number" className={input} min={1000} max={1000000} value={spec.capital||''} disabled={busy} onChange={e=>update({capital:Number(e.target.value)})}/></label>
          <label className="text-xs text-muted">研究方式<select className={input} value={spec.mode} disabled={busy} onChange={e=>update({mode:e.target.value as Spec['mode']})}>
            <option value="local">本地规则 · 6 组</option><option value="defensive">固定防守 · 半仓</option></select></label>
          <button className="inline-flex h-10 items-center justify-center gap-2 self-end rounded-btn bg-accent px-5 text-sm font-medium text-white hover:brightness-110 disabled:opacity-50 sm:col-span-2 xl:col-span-1"
            disabled={busy||active||!spec.symbol||invalid}
            onClick={()=>{setId('');observe.reset();run.mutate(spec)}}>
            {busy||active?<Loader2 size={15} className="animate-spin"/>:<Play size={15}/>} {run.isPending||active?'正在研究':'开始研究'}
          </button>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-muted">
          <label className="flex items-center gap-1.5"><input type="checkbox" checked={spec.fill} disabled={busy} onChange={e=>update({fill:e.target.checked})}/>本地日线校验失败时在线补查</label>
          <label className="flex items-center gap-1.5"><input type="checkbox" checked={spec.check} disabled={busy||spec.asset!=='etf'} onChange={e=>update({check:e.target.checked})}/>扶摇交叉核对（仅 ETF）</label>
          <span>另取 40 日预热 · 单边滑点 0.05% · 最低佣金 ¥5 / 笔</span>
          <span>模拟佣金万 2.5 · 仅股票卖出另计万 5 印花税</span>
        </div>
        {spec.fill && <p className="mt-2 text-xs leading-5 text-muted">补查会向当前日线源请求整个窗口。使用 StockSDK 且已启用备用源时，ETF 缺行情可改用腾讯整段原始日线。</p>}
        {invalid&&<p role="alert" className="mt-3 text-xs text-warning">模拟本金应为 1,000 至 1,000,000 的整数。</p>}
        {spec.mode==='defensive' && !current?.test && <p className="mt-3 rounded-lg border border-accent/20 bg-accent/5 p-3 text-xs leading-5 text-muted">{defensiveRule} 固定参数直接检验，同期对照半仓买入持有。</p>}
        {spec.check&&<p className="mt-2 text-xs text-muted">只核对交易日期和涨跌幅。缺组或单日偏差超过 1 个百分点会暂停，前复权价不写入原始行情。</p>}
      </section>
      {fault&&<p role="alert" className="rounded-lg border border-warning/40 p-3 text-sm text-warning">{errorText(fault)}</p>}
      <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1fr)_315px] xl:grid-cols-[minmax(0,1fr)_345px]">
        <div className="min-w-0 space-y-4">
          {run.isPending || (id&&record.isPending) ? <div role="status" className={panel+' flex items-center gap-3 text-sm'}><Loader2 size={18} className="animate-spin text-accent"/>{run.isPending?'核验行情并运行实验，请稍候…':'读取实验…'}</div>
            :current?<Results key={current.id} report={current} assetName={selectedName} busy={busy||active} onObserve={()=>observe.mutate(current.id)}/>:<Guide defensiveMode={spec.mode==='defensive'}/>}
        </div>
        <aside className="min-w-0 space-y-4">
          <section className={panel}>
            <div className="mb-3 flex items-center justify-between"><h2 className="flex items-center gap-2 text-sm font-semibold"><History size={16} className="text-accent"/>实验记录</h2>
              <button aria-label="刷新实验记录" className="text-muted hover:text-accent" disabled={history.isFetching} onClick={()=>{void history.refetch();if(id)void record.refetch()}}><RefreshCw size={15} className={history.isFetching?'animate-spin':''}/></button>
            </div>
            {history.isError&&<p role="alert" className="text-xs text-warning">{errorText(history.error)}</p>}
            {history.isPending?<span className="text-xs text-muted">读取中…</span>:history.data?.items.length===0&&<p className="text-xs leading-5 text-muted">还没有实验。选择标的后即可运行，失败记录也会保留。</p>}
            {!!history.data?.damaged&&<p className="text-xs text-warning">{history.data.damaged} 份记录未通过校验</p>}
            <div className="max-h-[480px] space-y-1 overflow-y-auto">
              {history.data?.items.map(h=><button key={h.id} disabled={busy} aria-pressed={id===h.id} onClick={()=>{
                run.reset();observe.reset();setId(h.id);setSpec(h.spec);setTerm('');setName(h.name?.trim() || '')
              }}
                className={'w-full rounded-lg border p-2.5 text-left text-xs transition-colors '+(id===h.id?'border-accent/30 bg-accent/10':'border-transparent hover:bg-elevated')}>
                <div className="flex items-center justify-between gap-2"><strong className="min-w-0 break-words text-sm" title={h.symbol}>{displayName(h.symbol, h.name)}</strong>
                  {h.net!=null?<span className={'shrink-0 font-mono '+tint(h.net)}>{percent(h.net)}</span>:<ArrowRight size={13} className="shrink-0"/>}</div>
                <div className="mt-1 flex flex-wrap justify-between gap-1 text-muted"><span>{h.created.slice(5,16).replace('T',' ')}</span><span>{modeLabels[h.mode]}{h.mode!=='defensive' && ` · ${h.count} 组`} · {statuses[h.status]}</span></div>
              </button>)}
            </div>
            {!!history.data?.items.length&&<p className="mt-2 text-[11px] text-muted">最多显示最近 40 份 · 右侧为留出段收益</p>}
          </section>
        </aside>
      </div>
    </main></>
}
