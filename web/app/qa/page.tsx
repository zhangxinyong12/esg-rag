'use client'
import {useEffect, useRef, useState} from 'react'
import {ArrowUp, ArrowUpRight, BookOpen, Building2, CalendarDays, Check, ChevronDown, FileSearch, GitCompareArrows, History, Layers, LoaderCircle, Search, Sparkles, Waypoints, X} from 'lucide-react'
import {Answer, ApiError, Company, Fact, Pipeline, request} from '@/lib/client'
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
    text:`${first.name}${first.years[0]}年开展了哪些环境与安全管理措施？`, need:{codes:[],years:[]}}] : []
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

export default function Home(){
  const [catalog,setCatalog]=useState<Company[]>()
  const [failure,setFailure]=useState(false)
  const [companies,setCompanies]=useState<string[]>([])
  const [years,setYears]=useState<string[]>([])
  const [rerank,setRerank]=useState(false)
  const [showPanel,setShowPanel]=useState(true)
  const [value,setValue]=useState('')
  const [loading,setLoading]=useState(false)
  const [error,setError]=useState('')
  const [answer,setAnswer]=useState<Answer>()
  const [failurePipeline,setFailurePipeline]=useState<Pipeline>()
  const [question,setQuestion]=useState('')
  const [selected,setSelected]=useState<Fact>()
  const input=useRef<HTMLTextAreaElement>(null)
  const count=catalog?.reduce((n,c)=>n+c.years.length,0)
  const periods=[...new Set(catalog?.flatMap(c=>c.years))].sort()
  const compact=Boolean(question)
  function load(){
    setFailure(false)
    request<{companies:Company[]}>('catalog').then(r=>setCatalog(r.companies)).catch(()=>setFailure(true))
  }
  useEffect(load,[])
  async function ask(q:string,example=false){
    if(!q.trim() || loading || !count)return
    if(example){setCompanies([]);setYears([]);setValue(q)}
    setQuestion(q.trim());setLoading(true);setError('');setAnswer(undefined);setFailurePipeline(undefined)
    try{
      // 面板开启时带 debug:true；debug 只增不改，答案内容与不带面板时一致。
      setAnswer(await request<Answer>('ask','POST',{question:q.trim(),rerank,debug:showPanel,
        companies:example?[]:companies,years:example?[]:years.map(Number)}))
    }catch(e){
      // 503 等失败响应携带已完成阶段的部分过程，错误态也渲染面板。
      if(e instanceof ApiError && e.pipeline) setFailurePipeline(e.pipeline)
      setError((e as Error).message)
    }
    finally{setLoading(false)}
  }
  const pipeline = answer?.pipeline ?? failurePipeline
  // 面板块跳原页：复用预览弹窗，报告元数据取自 context 块自带字段。
  function openPage(reportId:number, page:number){
    const b = pipeline?.stages.context?.blocks?.find(x=>x.report_id===reportId)
      ?? pipeline?.stages.context?.dropped?.find(x=>x.report_id===reportId)
    if(!b)return
    setSelected({id:String(reportId), code:b.code, name:b.name, year:b.year, title:b.title,
      pages:b.pages, page, section:b.section, claim:'', quote:''})
  }
  function reset(){
    setValue('');setQuestion('');setAnswer(undefined);setError('');input.current?.focus()
  }
  return <><Header/>
    <main className={'research'+(compact?' compact':'')}>
      <div className="scenery" aria-hidden="true"/>
      <div className="column">
        <div className="intro"><h1>向 <span>ESG</span> 报告提问</h1>
          {failure?<p role="alert">无法加载报告。<button onClick={load}>重新连接</button></p>:
            !catalog?<p>正在读取报告…</p>:!count?<p>暂无已启用的报告，请联系管理员。</p>:
              <p>{catalog.length} 家公司<i/>{count} 份中文报告<i/>{periods[0]}{periods.length>1?' — '+periods.at(-1):''} 年</p>}
        </div>
        <section className="composer" aria-label="提问与筛选">
          <textarea ref={input} aria-label="研究问题" placeholder="输入你关心的 ESG 议题，或对比不同公司、年度的实践…"
            value={value} maxLength={500} onChange={e=>setValue(e.target.value)}
            onKeyDown={e=>{
              if(e.key==='Enter' && !e.shiftKey && !e.nativeEvent.isComposing){
                e.preventDefault();void ask(value)
              }
            }}/>
          <div className="toolbar">
            <Selector company items={(catalog||[]).map(c=>({id:c.code,name:c.name}))} selected={companies} change={setCompanies}/>
            <Selector items={periods.map(y=>({id:String(y),name:y+' 年'})).reverse()} selected={years} change={setYears}/>
            <button className={'rank'+(rerank?' active':'')} title="对候选证据进行语义重排，增加一次模型调用" aria-pressed={rerank} onClick={()=>setRerank(!rerank)}>{rerank?<Check/>:<Layers/>}重排</button>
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
          {loading && <div className="notice" role="status"><LoaderCircle className="spin"/>正在检索报告并核对引文…</div>}
          {error && <div role="alert" className="notice error">{error}</div>}
          {answer?.facts.map((fact,i)=><article key={i}>
            <h3>{fact.name}<small>{fact.code}</small><span>{fact.year} 年</span></h3>
            <p>{fact.claim}</p>
            <button className="quote" onClick={()=>setSelected(fact)}>
              <q>{fact.quote}</q>
              <span><FileSearch/>{fact.title} · {fact.section}<strong>PDF 第 {fact.page} 页 <ArrowUpRight/></strong></span>
            </button>
          </article>)}
          {answer?.message && <div className="notice">{answer.message}</div>}
          {pipeline && showPanel && <PipelinePanel pipeline={pipeline} onOpenPage={openPage}/>}
        </section>}
      </div>
      <SiteFooter note="回答仅依据已启用的报告生成，重要信息请核对 PDF 原页。"/>
    </main>
    {selected && <Preview report={selected} initial={selected.page} close={()=>setSelected(undefined)}/>}
  </>
}
