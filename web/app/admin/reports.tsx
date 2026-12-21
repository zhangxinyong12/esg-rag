'use client'
import {useState} from 'react'
import {ChevronLeft, ChevronRight, Database, FileText, Search, SlidersHorizontal} from 'lucide-react'
import {Dashboard, Entry, request} from '@/lib/client'
import {Preview} from '../parts'

const size=10
const fmt=(n:number)=>n.toLocaleString('zh-CN')
const tasks:Record<string,string>={document:'报告向量',query:'问题向量',answer:'答案生成',rerank:'重排',ocr:'图片识别'}

export default function Reports({initial}:{initial:Dashboard}){
  const [rows,setRows]=useState(initial.reports)
  const [tab,setTab]=useState(0)
  const [search,setSearch]=useState('')
  const [year,setYear]=useState('')
  const [page,setPage]=useState(0)
  const [preview,setPreview]=useState<{row:Entry;page:number}>()
  const [pending,setPending]=useState('')
  const [message,setMessage]=useState('')
  const filtered=rows.filter(r=>(!year||year===String(r.year))&&
    (r.code+r.name+r.title+r.year).includes(search.trim()))
  const {models,config,usage}=initial
  const stats=[['已启用报告',rows.filter(r=>r.enabled).length+' / '+rows.length],['收录公司',new Set(rows.map(r=>r.code)).size],
    ['已索引页数',fmt(rows.reduce((n,r)=>n+r.indexed,0))],['文本分块',fmt(rows.reduce((n,r)=>n+r.blocks,0))]]
  async function toggle(r:Entry){
    setPending(r.id);setMessage('')
    try{
      const change=await request<{enabled:boolean}>('admin/'+r.id,'PATCH',{enabled:!r.enabled})
      setRows(old=>old.map(item=>item.id===r.id?{...item,enabled:change.enabled}:item))
      setMessage(`${r.name} ${r.year} 年报告已${change.enabled?'启用':'停用'}。`)
    }catch(e){setMessage((e as Error).message)}
    finally{setPending('')}
  }
  return <main className="admin">
    <div className="between"><h1>管理后台</h1><small><Database/>{config.index==='family'?'MinerU · 父子分块':config.index==='mineru'?'MinerU · 结构化分块':'PDF 文本基线'}</small></div>
    <div className="stats">{stats.map(([name,value])=><div key={name}><span>{name}</span><b>{value}</b></div>)}</div>
    <div className="tabs">
      <button aria-pressed={tab===0} onClick={()=>setTab(0)}><FileText/>报告管理</button>
      <button aria-pressed={tab===1} onClick={()=>setTab(1)}><SlidersHorizontal/>检索与用量</button>
    </div>
    {tab===0?<section className="panel">
      <div className="tools">
        <label className="find"><Search/><input type="search" placeholder="搜索公司、代码或报告名" value={search}
          onChange={e=>{setSearch(e.target.value);setPage(0)}}/></label>
        <select aria-label="报告年度" value={year} onChange={e=>{setYear(e.target.value);setPage(0)}}>
          <option value="">全部年度</option>{[...new Set(rows.map(r=>r.year))].map(y=><option key={y} value={y}>{y} 年</option>)}
        </select><small role="status">{message||'停用后立即退出检索，保留索引与原件。'}</small>
      </div>
      <table className="reports"><thead><tr><th>公司 / 报告</th><th>年度</th><th>索引页 / 总页</th><th>向量 / 分块</th><th>已引用原页</th><th>参与检索</th></tr></thead>
        <tbody>{filtered.slice(page*size,(page+1)*size).map(r=><tr key={r.id}>
          <td><button className="file" onClick={()=>setPreview({row:r,page:1})}>
            <b>{r.name} <small>{r.code}</small></b><span>{r.title}</span></button></td>
          <td data-label="年度">{r.year}</td>
          <td data-label="索引页 / 总页">{r.indexed} / {r.pages}</td>
          <td data-label="向量 / 分块" className={r.vectors!==r.blocks?'incomplete':''}>{r.vectors} / {r.blocks}</td>
          <td data-label="已引用原页"><div className="citations">{r.citations.length?r.citations.map(p=>
            <button key={p} onClick={()=>setPreview({row:r,page:p})}>第 {p} 页</button>):'暂无'}</div></td>
          <td data-label="参与检索"><button className="switch" role="switch" aria-checked={r.enabled} disabled={!!pending}
            aria-label={r.name+r.year+'年参与检索'} onClick={()=>toggle(r)}><i/>{r.enabled?'启用':'停用'}</button></td>
        </tr>)}</tbody></table>
      {!filtered.length&&<div className="notice">暂无匹配报告。</div>}
      <div className="pagination"><span>共 {filtered.length} 份</span>
        <button disabled={!page} aria-label="上一页" onClick={()=>setPage(page-1)}><ChevronLeft/></button>
        {page+1} / {Math.max(1,Math.ceil(filtered.length/size))}
        <button disabled={(page+1)*size>=filtered.length} aria-label="下一页" onClick={()=>setPage(page+1)}><ChevronRight/></button></div>
    </section>:<>
      <section className="panel config">
        <h2>检索配置</h2>
        <dl>{[
          ['向量检索',config.embedding+' · '+config.dim+' 维'],
          ['重排模型',config.rerank+' · 默认关闭，可在提问时开启'],
          ['回答生成',config.chat],
          ['补充识别',config.ocr+' · 仅用于 MinerU 缺字区域'],
          ['存储与排序','PostgreSQL · pgvector '+config.engine+' · 精确余弦距离'],
          ['检索融合','中文双字 BM25 + 语义检索 · RRF'],
          ...Object.entries(models).map(([m,n])=>[m===config.embedding?'默认向量':'对照向量',m+' · '+fmt(n)+' 个唯一向量'])
        ].map(([title,value])=><div key={value}><dt>{title}</dt><dd>{value}</dd></div>)}</dl>
      </section>
      <section className="panel config"><h2>百炼累计用量</h2>
        <p>所有索引版本的成功调用，按北京地域原价估算约 ¥{usage.reduce((n,u)=>n+u.cost,0).toFixed(4)}，实际费用以账单为准。</p>
        <div className="scroll"><table><thead><tr><th>模型</th><th>用途</th><th>请求数</th><th>输入 Token</th><th>输出 Token</th><th>估算费用</th></tr></thead>
          <tbody>{usage.map(u=><tr key={u.model+u.task}><td>{u.model}</td><td>{tasks[u.task]||u.task}</td><td>{fmt(u.count)}</td>
            <td>{fmt(u.input)}</td><td>{fmt(u.output)}</td><td>¥{u.cost.toFixed(6)}</td></tr>)}</tbody></table></div>
      </section></>}
    {preview && <Preview report={preview.row} initial={preview.page} close={()=>setPreview(undefined)}/>}
  </main>
}
