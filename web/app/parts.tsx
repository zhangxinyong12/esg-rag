'use client'
import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, BookOpenText, ChevronLeft, ChevronRight, ExternalLink, LogOut, Settings2, X, ZoomIn, ZoomOut } from 'lucide-react'
import { Pipeline, Report, request } from '@/lib/client'

export function Header({admin=false, login=false}:{admin?:boolean; login?:boolean}) {
  const [error,setError]=useState('')
  async function logout(){
    try {await request('session','DELETE'); window.location.replace('/')}
    catch {setError('退出失败，请重试')}
  }
  return <header className="mast"><div>
    <a className="brand" href="/"><svg viewBox="0 0 40 40" width="36" height="36" aria-hidden="true">
      <rect width="40" height="40" rx="12" fill="#11594d"/><path d="M6 12C13 10 17 16 19 24V32C15 26 11 25 6 25Z" fill="#b9dc92"/><path d="M34 7C22 8 17 19 21 32C24 23 36 24 34 7Z" fill="#fcfff4"/>
    </svg>ESG <span>研究台</span></a>
    <nav>{admin || login ? <a href="/qa"><BookOpenText/>研究问答</a> :
      <a href="/admin"><Settings2/>管理后台<ArrowUpRight size={14}/></a>}
      {admin && <button onClick={logout}><LogOut/>{error || '退出'}</button>}</nav>
  </div></header>
}

// 全站页脚：左侧中性版权行（note 为问答页的数据提示），右侧两个外链。
export function SiteFooter({note}:{note?:string}){
  return <footer className="site-footer"><div className="foot-left">
    <span>© 2026 ESG 研究台 · 数据基于公开披露的上市公司 ESG 报告</span>
    {note && <p>{note}</p>}
  </div>
  <nav>
    <a href="https://github.com/zhangxinyong12" target="_blank" rel="noopener noreferrer">GitHub<ArrowUpRight size={13}/></a>
    <a href="https://github.com/zhangxinyong12/esg-rag" target="_blank" rel="noopener noreferrer">项目仓库<ArrowUpRight size={13}/></a>
  </nav></footer>
}

export function Preview({report, initial, close}:{report:Report;initial:number;close:()=>void}){
  const ref = useRef<HTMLDialogElement>(null)
  const [page,setPage]=useState(initial)
  const [zoom,setZoom]=useState(false)
  const [state,setState]=useState('loading')
  useEffect(()=>{
    const el=ref.current!
    el.showModal()
    return ()=>el.close()
  },[])
  function go(p:number){
    if(p<1 || p>report.pages || !Number.isInteger(p) || p===page)return
    setPage(p); setState('loading'); setZoom(false)
  }
  return <dialog ref={ref} aria-label="PDF 原页" onCancel={close} className="viewer">
    <div className="viewer-title"><div><b>{report.name} · {report.year} 年</b><p>{report.title}</p></div>
      <button aria-label="关闭预览" onClick={close}><X/></button></div>
    <div className="viewer-tools">
      <button aria-label="上一页" disabled={page===1} onClick={()=>go(page-1)}><ChevronLeft/></button>
      <label>PDF 第 <input type="number" aria-label="物理页码" min={1} max={report.pages} key={page} defaultValue={page}
        onKeyDown={e=>{if(e.key==='Enter') e.currentTarget.blur()}}
        onBlur={e=>{go(Number(e.target.value));e.target.value=String(page)}}/> / {report.pages} 页</label>
      <button aria-label="下一页" disabled={page===report.pages} onClick={()=>go(page+1)}><ChevronRight/></button>
      <button aria-label={zoom?'缩小':'放大'} onClick={()=>setZoom(!zoom)}>{zoom?<ZoomOut/>:<ZoomIn/>}</button>
      <a href={`/api/reports/${report.id}/pdf#page=${page}`} target="_blank" rel="noopener">原 PDF <ExternalLink/></a>
    </div>
    <div key={page} className={'sheet'+(zoom?' zoom':'')}>
      {state==='loading' && <p role="status">正在读取原页…</p>}
      {state==='error'? <p role="alert">无法读取原页，请检查报告是否可用。</p>:
        <img alt={`${report.name} ${report.year} 年 PDF 第 ${page} 页`} src={`/api/reports/${report.id}/pages/${page}`}
          hidden={state==='loading'} onLoad={()=>setState('ready')} onError={()=>setState('error')}/>}
    </div>
  </dialog>
}

// 问答全过程面板：按 ⓪+8 步折叠展示 /ask debug 响应中的中间产物；只读，不影响检索与生成。
const ms = (st:{ms?:number}) => st.ms==null ? '' : ` · ${Math.round(st.ms)} ms`
const score = (v:number|null|undefined) => v==null ? '—' : v.toFixed(4)

export function PipelinePanel({pipeline, onOpenPage}:{pipeline:Pipeline; onOpenPage:(reportId:number, page:number)=>void}){
  const s = pipeline.stages
  const arrow = (c:{rank_fusion:number; rank_rerank:number}) =>
    c.rank_rerank < c.rank_fusion ? '↑' : c.rank_rerank > c.rank_fusion ? '↓' : '—'
  const recalled = new Map((s.recall?.candidates ?? []).map(c=>[c.key, c]))
  const label = (key:string) => { const r = recalled.get(key)
    return r ? `${r.name}（${r.code}）${r.year} 年 · 第 ${r.page} 页 · ${r.section}` : key }
  return <section className="pipeline" aria-label="问答全过程">
    <p className="hint">本页展示这次问答的真实中间过程，仅供理解与核查；刷新后不保留。</p>
    {s.routing && <details>
      <summary>⓪ 意图路由 · {s.routing.route === 'pass' ? '常规问题 · 通过' : `命中（${s.routing.kind}）· 返回客服话术`}{ms(s.routing)}</summary>
      <div className="rows">
        {s.routing.route === 'pass'
          ? <p className="row">判定为常规检索问题，继续后续流程。</p>
          : <p className="row">命中规则「{s.routing.matched}」，返回固定客服话术，未执行检索与生成。</p>}
        {s.routing.floor && <p className="row muted">分数门槛：最高融合分 {score(s.routing.floor.top_score)} · 阈值 {score(s.routing.floor.threshold)} · {s.routing.floor.triggered ? '低于阈值，判定超范围，已跳过重排与生成。' : '通过。'}</p>}
      </div>
    </details>}
    {s.scope && <details>
      <summary>① 范围解析 · {s.scope.companies?.length ?? 0} 家公司 × {s.scope.years?.length ?? 0} 个年度{ms(s.scope)}</summary>
      <div className="rows">
        {s.scope.error ? <p className="fail">{s.scope.error}</p> :
          <p className="row">{(s.scope.companies ?? []).join('、') || '全部样本'} · {(s.scope.years ?? []).join('、')} 年</p>}
        {s.scope.basis && <p className="row muted">{s.scope.basis.params ? '范围来自筛选参数；' : '范围来自问题识别：'}{[
          [...s.scope.basis.names, ...s.scope.basis.codes].join('、') || '未命中公司',
          `年度 ${s.scope.basis.years.join('、') || '未命中'}`,
          s.scope.basis.ranges.length ? `区间 ${s.scope.basis.ranges.map(r=>r.join('–')).join('、')}` : '',
        ].filter(Boolean).join('；')}</p>}
      </div>
    </details>}
    {s.decompose && <details>
      <summary>①+ 查询分解 · {s.decompose.fallback ? '失败回退原始问题' : `${(s.decompose.sub_queries ?? []).length} 个子问题`}{s.decompose.cached && <span className="badge">缓存</span>}{ms(s.decompose)}</summary>
      <div className="rows">
        {(s.decompose.sub_queries ?? []).map((sq, i) => <p className="row" key={i}>{sq}</p>)}
        {s.decompose.fallback && <p className="row">分解调用失败（{s.decompose.error ?? '未知'}），回退原始问题单路检索。</p>}
      </div>
    </details>}
    {s.embed && <details>
      <summary>② 查询嵌入 · {s.embed.model}{s.embed.cached && <span className="badge">缓存</span>}{ms(s.embed)}</summary>
      <div className="rows"><p className="row">嵌入模型 {s.embed.model}；{s.embed.cached ? '问题向量取自缓存，未调用嵌入接口。' : '本次调用了嵌入接口。'}</p></div>
    </details>}
    {s.recall && <details>
      <summary>③ 召回融合 · {s.recall.total ?? 0} 条候选{(s.recall.runs ?? 0) > 1 ? ` · ${s.recall.runs} 路` : ''}{ms(s.recall)}</summary>
      <div className="rows">
        <p className="row muted">BM25 与稠密分数为原始值（稠密为距离，越小越近），RRF 为融合值，均保留 4 位小数；同页多块只保留融合序首位。</p>
        {(s.recall.candidates ?? []).map(c=><div className="row" key={c.key}>
          <b>{c.name}（{c.code}）{c.year} 年 · 第 {c.page} 页 · {c.section}</b>
          <span>bm25 {score(c.scores.bm25)} · dense {score(c.scores.dense)} · rrf {score(c.scores.rrf)}</span>
          <p>{c.text}</p>
        </div>)}
        {!(s.recall.candidates ?? []).length && <p className="row">召回为空。</p>}
      </div>
    </details>}
    {s.rerank && <details>
      <summary>④ 重排 · {s.rerank.model ?? ''}{s.rerank.cached ? ' · 缓存' : ''}{ms(s.rerank)}</summary>
      <div className="rows">
        <p className="row muted">↑↓ 以重排相对融合进入序为基准；重排全局序再按公司×年度分组交错后送入上下文。</p>
        {(s.rerank.candidates ?? []).map(c=><div className="row" key={c.key}>
          <b>{label(c.key)}</b>
          <span>重排分 {score(c.rerank_score)} · 融合进入序第 {c.rank_fusion} → 重排全局序第 {c.rank_rerank} {arrow(c)}</span>
        </div>)}
      </div>
    </details>}
    {s.context && <details>
      <summary>⑤ 上下文组装 · 送入 {(s.context.blocks ?? []).length} 块{s.context.dropped?.length ? ` · 预算丢弃 ${(s.context.dropped).length} 块` : ''}{ms(s.context)}</summary>
      <div className="rows">
        <p className="row muted">约 {s.context.tokens_estimate ?? '—'} tokens；点击块可展开全文。</p>
        {(s.context.blocks ?? []).map(b=><details className="row" key={b.key}>
          <summary>{b.name} {b.year} 年 · 第 {b.page} 页 · {b.section}</summary>
          <pre>{b.text}</pre>
          <div className="acts"><button onClick={()=>onOpenPage(b.report_id, b.page)}>看原页</button></div>
        </details>)}
        {(s.context.dropped ?? []).map(b=><div className="row" key={b.key}>
          <b>{b.name} {b.year} 年 · 第 {b.page} 页 · {b.section}</b><span className="muted"> · 超出 token 预算被丢弃（{b.reason}）</span>
          <p>{b.text}</p>
          <div className="acts"><button onClick={()=>onOpenPage(b.report_id, b.page)}>看原页</button></div>
        </div>)}
        {!(s.context.blocks ?? []).length && <p className="row">没有块进入提示词。</p>}
      </div>
    </details>}
    {s.prompt && <details>
      <summary>⑥ 提示词{ms(s.prompt)}</summary>
      <div className="rows">
        <p className="row muted">system</p><pre>{s.prompt.system}</pre>
        <p className="row muted">user（问题与片段）</p><pre>{s.prompt.user}</pre>
      </div>
    </details>}
    {s.generate && <details>
      <summary>⑦ 生成 · {s.generate.model}{s.generate.cached && <span className="badge">缓存</span>}{s.generate.leak && <span className="badge">已拦截泄露</span>}{ms(s.generate)}</summary>
      <div className="rows">
        {s.generate.leak && <p className="row">输出含提示词指纹「{s.generate.leak.hit}」，整条响应已替换为安全话术，未对外展示。</p>}
        <p className="row">{s.generate.usage ? `本次用量 ${s.generate.usage.total} tokens（输出 ${s.generate.usage.output}）` :
          s.generate.cached ? '缓存命中，无本次用量' : '用量未知'}</p>
        {s.generate.raw != null && <details className="row"><summary>原始返回 JSON</summary><pre>{s.generate.raw}</pre></details>}
        {s.generate.facts != null && <details className="row"><summary>解析得到 {Array.isArray(s.generate.facts) ? s.generate.facts.length : 0} 条 facts</summary>
          <pre>{JSON.stringify(s.generate.facts, null, 2)}</pre></details>}
      </div>
    </details>}
    {s.verify && <details>
      <summary>⑧ 引用校验 · {(s.verify.facts ?? []).length} 条{ms(s.verify)}</summary>
      <div className="rows">
        <p className="row muted">逐字比对针对片段原文；原页复核查证引文确出自该物理页；未展示的条目已被校验剔除。</p>
        {(s.verify.facts ?? []).map((f,i)=><div className="row" key={i}>
          <b>{f.key ?? '（来源缺失）'}</b>
          <span>逐字 {f.quote_ok ? '✓' : '✗'} · 原页 {f.page_ok==null ? '未复核' : f.page_ok ? '✓' : '✗'} · {f.shown ? '已展示' : '未展示'}</span>
        </div>)}
      </div>
    </details>}
    {s.synthesis && <details>
      <summary>⑨ 合成回答 · {s.synthesis.model}{s.synthesis.cached && <span className="badge">缓存</span>}{s.synthesis.leak && <span className="badge">已拦截泄露</span>}{ms(s.synthesis)}</summary>
      <div className="rows">
        <p className="row muted">阶段二把已校验 facts 流式合成为连贯回答；输出经缓冲滞后指纹扫描，命中即切断并改发安全话术。</p>
        {s.synthesis.leak && <p className="row">流式输出含提示词指纹「{s.synthesis.leak.hit}」，已立即切断，仅展示指纹前已放行的内容。</p>}
        <p className="row">{s.synthesis.usage ? `本次用量 ${s.synthesis.usage.total} tokens（输出 ${s.synthesis.usage.output}）` :
          s.synthesis.cached ? '缓存命中，一次性回放，无本次用量' : '用量未知'}</p>
        {s.synthesis.raw != null && <details className="row"><summary>原始返回全文</summary><pre>{s.synthesis.raw}</pre></details>}
      </div>
    </details>}
  </section>
}
