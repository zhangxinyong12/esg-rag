'use client'
import {useEffect, useRef, useState} from 'react'
import {ArrowUp, ArrowUpRight, BookOpen, Building2, CalendarDays, ChevronDown, GitCompareArrows, History, LoaderCircle, RotateCcw, Search, Sparkles, Waypoints, X} from 'lucide-react'
import {Company, Fact, Pipeline, request} from '@/lib/client'
import {Header, PipelinePanel, Preview, SiteFooter} from '../parts'

const examples = [
  {title:'单家公司', icon:Building2, text:'贵州茅台2025年怎样利用酿酒副产物开发可降解包装材料？', need:{codes:['600519'], years:[2025]}},
  {title:'跨年对比', icon:History, text:'格力电器2023年和2025年在废旧家电逆向物流回收上分别采取了什么办法？', need:{codes:['000651'], years:[2023,2025]}},
  {title:'跨公司对比', icon:GitCompareArrows, text:'2025年金风科技和三峡能源有哪些监测鸟类活动、预防鸟撞的措施？', need:{codes:['002202','600905'], years:[2025]}},
]

// 示例必须命中实际收录范围；只导入最小样本时回退为首个公司第一年的通用问题。
function shown(catalog:Company[]|undefined){
  if(!catalog) return []
  const has=(need:{codes:string[];years:number[]})=>need.codes.every(c=>
    catalog.some(x=>x.code===c && need.years.every(y=>x.years.includes(y))))
  const fit=examples.filter(e=>has(e.need))
  if(fit.length) return fit
  const first=catalog[0]
  return first ? [{title:'开始提问', icon:Sparkles,
    text:`${first.name}${first.years.at(-1)}年年度报告中有哪些经营与财务亮点？`, need:{codes:[],years:[]}}] : []
}

function Selector({items, selected, change, company=false}:{
  items:{id:string;name:string}[]; selected:string[];change:(v:string[])=>void;company?:boolean
}){
  const [open,setOpen]=useState(false)
  const [search,setSearch]=useState('')
  const ref=useRef<HTMLDivElement>(null)
  useEffect(()=>{
    if(!open)return
    const outside=(e:PointerEvent)=>{if(!ref.current?.contains(e.target as Node))setOpen(false)}
    document.addEventListener('pointerdown',outside)
    return ()=>document.removeEventListener('pointerdown',outside)
  },[open])
  const label=company?'公司':'年度'
  const shown=items.filter(i=>(i.name+i.id).includes(search.trim()))
  return <div className="selector" ref={ref} onKeyDown={e=>{
    if(e.key==='Escape'){setOpen(false);ref.current?.querySelector('button')?.focus()}
  }} onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setOpen(false)}}>
    <button className={'filter'+(selected.length?' selected':'')} aria-expanded={open} onClick={()=>{setSearch('');setOpen(!open)}}>
      {company?<Building2/>:<CalendarDays/>}
      {selected.length===0?'全部'+label:selected.length===1?items.find(i=>i.id===selected[0])?.name:`${selected.length} ${company?'家公司':'个年度'}`}
      <ChevronDown size={15}/>
    </button>
    {open && <div className="dropdown">
      {company && <label className="find"><Search/><input autoFocus placeholder="公司简称或代码" value={search} onChange={e=>setSearch(e.target.value)}/></label>}
      <div className="between"><span>{label}可多选</span><button onClick={()=>change([])}>清空</button></div>
      <div className="options">{shown.map(({id,name})=><label key={id}>
        <input type="checkbox" checked={selected.includes(id)} onChange={()=>change(selected.includes(id)?selected.filter(v=>v!==id):[...selected,id])}/>
        {name} {company && <small>{id}</small>}</label>)}
        {!shown.length && <p>未找到匹配公司</p>}</div>
    </div>}
  </div>
}

// 流式回答状态：stages 为管线进度，facts 为校验通过的引用，text 为已收到的合成正文。
type Stream = {
  stages:Record<string,{ms?:number; skipped?:boolean}>
  facts:Fact[]
  text:string
  message:string
  replaced:boolean
  pipeline?:Pipeline
  phase:'loading'|'done'|'error'
  error:string
}

const blank:Stream = {stages:{}, facts:[], text:'', message:'', replaced:false, phase:'loading', error:''}

// 管线进度条顺序与后端 stage 事件一一对应；分解关闭时后端发 skipped。
const stripStages:[string,string][] = [
  ['routing','意图路由'], ['scope','范围解析'], ['decompose','查询分解'],
  ['recall','召回融合'], ['rerank','重排'], ['context','上下文组装'],
]

function StageStrip({stages}:{stages:Stream['stages']}){
  const activeKey = stripStages.find(([key]) => !stages[key])?.[0]
  return <div className="stage-strip" role="status" aria-label="检索进度">
    {stripStages.map(([key, label]) => {
      const st = stages[key]
      return <span key={key} title={st?.skipped ? '该阶段已关闭' :
          st?.ms != null ? `${Math.round(st.ms)} ms` : undefined}
        className={st ? 'done'+(st.skipped?' skipped':'') : key===activeKey ? 'active' : ''}>
        {st ? (st.skipped ? '↷' : '✓') : key===activeKey ? '●' : '·'}{label}
      </span>
    })}
  </div>
}

// 正文渲染：[n] 上标可点击跳到参考来源；流式进行中显示闪烁光标。
function RichAnswer({text, citations, onJump, loading}:{text:string; citations:Fact[]; onJump:(n:number)=>void; loading:boolean}){
  return <p className="stream-body">
    {text.split(/(\[\d+\])/g).map((part, i) => {
      const m = /^\[(\d+)\]$/.exec(part)
      const n = m ? Number(m[1]) : 0
      if (m && citations[n-1])
        return <sup key={i}><button className="mark" onClick={()=>onJump(n)}>[{n}]</button></sup>
      return <span key={i}>{part}</span>
    })}
    {loading && <span className="cursor" aria-hidden="true"/>}
  </p>
}

export default function Home(){
  const [catalog,setCatalog]=useState<Company[]>()
  const [failure,setFailure]=useState(false)
  const [companies,setCompanies]=useState<string[]>([])
  const [years,setYears]=useState<string[]>([])
  const [showPanel,setShowPanel]=useState(true)
  const [value,setValue]=useState('')
  const [loading,setLoading]=useState(false)
  const [result,setResult]=useState<Stream>()
  const [question,setQuestion]=useState('')
  const [selected,setSelected]=useState<Fact>()
  const [seenMarks,setSeenMarks]=useState<Set<number>>(new Set())
  const [flashMark,setFlashMark]=useState(0)
  const input=useRef<HTMLTextAreaElement>(null)
  const count=catalog?.reduce((n,c)=>n+c.years.length,0)
  const periods=[...new Set(catalog?.flatMap(c=>c.years))].sort()
  const compact=Boolean(question)
  function load(){
    setFailure(false)
    request<{companies:Company[]}>('catalog').then(r=>setCatalog(r.companies)).catch(()=>setFailure(true))
  }
  useEffect(load,[])
  // SSE 事件推进流式状态；正文里新出现的 [n] 标记触发对应参考来源渐入。
  function apply(kind:string, data:any, draft:Stream){
    if(kind==='stage'){draft.stages[data.stage]=data; return}
    if(kind==='citations'){draft.facts=data.facts; return}
    if(kind==='delta'){draft.text+=data.text; return}
    if(kind==='done'){
      draft.phase='done'; draft.message=data.message||'';
      draft.replaced=Boolean(data.replaced); draft.pipeline=data.pipeline; return}
    if(kind==='error'){
      draft.phase='error'; draft.error=data.message; draft.pipeline=data.pipeline}
  }
  async function ask(q:string, example=false){
    if(!q.trim() || loading || !count)return
    if(example){setCompanies([]);setYears([]);setValue(q)}
    setQuestion(q.trim());setLoading(true);setResult({...blank});setSeenMarks(new Set())
    try{
      // POST 不能用 EventSource：fetch + ReadableStream 手动解析 SSE。
      const r = await fetch('/api/ask/stream',{method:'POST',cache:'no-store',
        headers:{'content-type':'application/json'},
        body: JSON.stringify({question:q.trim(), debug:showPanel,
          companies:example?[]:companies, years:example?[]:years.map(Number)})})
      if(!r.ok){
        const detail = await r.json().catch(()=>null)
        setResult({...blank, phase:'error',
          error:detail?.detail||detail?.message||'请求未完成，请稍后重试。'})
        return
      }
      if(!r.body){setResult({...blank, phase:'error', error:'连接失败，请检查本地服务后重试。'});return}
      const reader = r.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      for(;;){
        const {done, value} = await reader.read()
        if(done) break
        buffer += decoder.decode(value, {stream:true})
        let split:number
        while((split = buffer.indexOf('\n\n')) >= 0){
          const block = buffer.slice(0, split)
          buffer = buffer.slice(split+2)
          let event = '', data = ''
          for(const line of block.split('\n')){
            if(line.startsWith('event: ')) event = line.slice(7).trim()
            else if(line.startsWith('data: ')) data = line.slice(6)
          }
          if(!event) continue
          setResult(prev => {
            const draft = prev ? {...prev, stages:{...prev.stages}, facts:[...prev.facts]} : {...blank}
            try{ apply(event, JSON.parse(data), draft) }catch{ /* 单个坏事件不中断整条流 */ }
            if(draft.text){
              const marks = new Set([...draft.text.matchAll(/\[(\d+)\]/g)].map(m=>Number(m[1])))
              setSeenMarks(old => {
                const next = new Set(old)
                let added = false
                for(const n of marks) if(!next.has(n) && draft.facts[n-1]){next.add(n);added=true}
                return added ? next : old
              })
            }
            return draft
          })
        }
      }
      // 流结束却没有终态事件：连接中断，按错误处理并提示重试。
      setResult(prev => prev && prev.phase==='loading'
        ? {...prev, phase:'error', error:'连接中断，回答未完成，请点击重试。'} : prev)
    }catch{
      setResult({...blank, phase:'error', error:'连接失败，请检查本地服务后重试。'})
    }
    finally{setLoading(false)}
  }
  // 引用编号首次出现在流式正文后，参考来源条目渐入；done 时全部展示。
  const cited = (n:number) => result?.phase==='done' || seenMarks.has(n)
  function jump(n:number){
    const item = document.getElementById(`cite-${n}`)
    item?.scrollIntoView({behavior:'smooth', block:'center'})
    if(item){setFlashMark(n); setTimeout(()=>setFlashMark(0), 1600)}
  }
  function reset(){
    setValue('');setQuestion('');setResult(undefined);input.current?.focus()
  }
  const pipeline = result?.pipeline
  const showAnswer = result?.text && !(result.phase==='done' && result.replaced)
  // 面板块跳原页：复用预览弹窗，报告元数据取自 context 块自带字段。
  function openPage(reportId:number, page:number){
    const b = pipeline?.stages.context?.blocks?.find(x=>x.report_id===reportId)
      ?? pipeline?.stages.context?.dropped?.find(x=>x.report_id===reportId)
    if(!b)return
    setSelected({id:String(reportId), code:b.code, name:b.name, year:b.year, title:b.title,
      pages:b.pages, page, section:b.section, claim:'', quote:''})
  }
  return <><Header/>
    <main className={'research'+(compact?' compact':'')}>
      <div className="scenery" aria-hidden="true"/>
      <div className="column">
        <div className="intro"><h1>向 <span>年度报告</span> 提问</h1>
          {failure?<p role="alert">无法加载报告。<button onClick={load}>重新连接</button></p>:
            !catalog?<p>正在读取报告…</p>:!count?<p>暂无已启用的报告，请联系管理员。</p>:
              <p>{catalog.length} 家公司<i/>{count} 份中文报告<i/>{periods[0]}{periods.length>1?' — '+periods.at(-1):''} 年</p>}
        </div>
        <section className="composer" aria-label="提问与筛选">
          <textarea ref={input} aria-label="研究问题" placeholder="输入你关心的财务指标或经营议题，或对比不同公司、年度的实践…"
            value={value} maxLength={500} onChange={e=>setValue(e.target.value)}
            onKeyDown={e=>{
              if(e.key==='Enter' && !e.shiftKey && !e.nativeEvent.isComposing){
                e.preventDefault();void ask(value)
              }
            }}/>
          <div className="toolbar">
            <Selector company items={(catalog||[]).map(c=>({id:c.code,name:c.name}))} selected={companies} change={setCompanies}/>
            <Selector items={periods.map(y=>({id:String(y),name:y+' 年'})).reverse()} selected={years} change={setYears}/>
            <button className="submit" disabled={!count||loading||!value.trim()} onClick={()=>ask(value)} aria-label="提问">
              {loading?<LoaderCircle className="spin"/>:<ArrowUp/>}<span>提问</span></button>
          </div>
        </section>
        {value.length>400 && <small className="length">{value.length} / 500</small>}
        {!compact && Boolean(count) && <section className="examples">
          <h2><Sparkles/>试试这些问题</h2>
          <div className="cards">{shown(catalog).map(({title,text,icon:Icon})=>
            <button key={title} onClick={()=>ask(text,true)}><span><i><Icon/></i>{title}<ArrowUpRight/></span>{text}</button>)}</div>
        </section>}
        {compact && <section className="results" aria-live="polite">
          <div className="between"><h2><BookOpen/>研究回答</h2>
            <div className="between">
              <button className={'rank'+(showPanel?' active':'')} title="展示检索、重排、提示词与引用校验的全过程"
                aria-pressed={showPanel} onClick={()=>setShowPanel(!showPanel)}><Waypoints/>全过程</button>
              <button disabled={loading} onClick={reset}><X/>新问题</button>
            </div></div>
          <p className="asked">{question}</p>
          {result && result.phase==='loading' && <StageStrip stages={result.stages}/>}
          {result?.phase==='error' && <div role="alert" className="notice error">
            {result.error}
            {result.text && <p className="partial">回答可能不完整，可重试。</p>}
            <button className="retry" onClick={()=>ask(question)}><RotateCcw size={14}/>重试</button>
          </div>}
          {showAnswer && <RichAnswer text={result!.text} citations={result!.facts}
            onJump={jump} loading={result!.phase==='loading'}/>}
          {result?.phase==='done' && result.message && <div className="notice">{result.message}</div>}
          {Boolean(result?.facts.length) && <div className="sources">
            <h3>参考来源</h3>
            {result!.facts.map((fact, i) => {
              const n = i+1
              return <div key={n} id={`cite-${n}`}
                className={'cite'+(cited(n)?' appear':'')+(flashMark===n?' flash':'')}>
                <span className="no">[{n}]</span>
                <div>
                  <button className="where" onClick={()=>setSelected(fact)}>
                    {fact.name}（{fact.code}）{fact.year} 年{fact.page ? ` · PDF 第 ${fact.page} 页` : " · 来源页未定位"} <ArrowUpRight size={13}/>
                  </button>
                  <p>{fact.claim}</p>
                </div>
              </div>
            })}
          </div>}
          {result?.phase==='done' && pipeline && showPanel && <PipelinePanel pipeline={pipeline} onOpenPage={openPage}/>}
        </section>}
      </div>
      <SiteFooter note="回答仅依据已启用的报告生成，重要信息请核对 PDF 原页。"/>
    </main>
    {selected && <Preview report={selected} initial={selected.page ?? 1} close={()=>setSelected(undefined)}/>}
  </>
}
