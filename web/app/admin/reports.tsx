'use client'
import {useState} from 'react'
import {ChevronLeft, ChevronRight, Database, FileText, Loader2, Scissors, Search, SlidersHorizontal, Trash2} from 'lucide-react'
import {ChunkBody, ChunkSummary, Dashboard, Entry, IngestStatus, request} from '@/lib/client'
import {Preview} from '../parts'
import Ingest from './ingest'

const size=10
const fmt=(n:number)=>n.toLocaleString('zh-CN')
const tasks:Record<string,string>={document:'报告向量',query:'问题向量',answer:'答案生成',rerank:'重排',ocr:'图片识别'}

export default function Reports({initial, ingest}:{initial:Dashboard; ingest:IngestStatus|null}){
  const [rows,setRows]=useState(initial.reports)
  const [tab,setTab]=useState(0)
  const [search,setSearch]=useState('')
  const [year,setYear]=useState('')
  const [page,setPage]=useState(0)
  const [preview,setPreview]=useState<{row:Entry;page:number}>()
  const [pending,setPending]=useState('')
  const [message,setMessage]=useState('')
  const [chunks,setChunks]=useState<{row:Entry;data:ChunkSummary}|undefined>()
  const [full,setFull]=useState<ChunkBody>()
  const [confirmRow,setConfirmRow]=useState<Entry>()
  const [editRow,setEditRow]=useState<Entry>()
  const [uploading,setUploading]=useState(false)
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
  async function openChunks(r:Entry){
    setChunks({row:r,data:await request<ChunkSummary>(`admin/reports/${r.id}/chunks`)})
  }
  async function expandChunk(row:Entry, chunkId:string){
    setFull(await request<ChunkBody>(`admin/reports/${row.id}/chunks/${chunkId}`))
  }
  async function remove(r:Entry, confirm:string){
    setPending(r.id);setMessage('')
    try{
      await request('admin/reports/'+r.id,'DELETE',{confirm})
      setRows(old=>old.filter(item=>item.id!==r.id))
      setConfirmRow(undefined)
      setMessage(`${r.name} ${r.year} 年报告已删除：索引与原文清理完成，PDF 移入回收区。`)
    }catch(e){setMessage((e as Error).message)}
    finally{setPending('')}
  }
  async function saveEdit(r:Entry, name:string, title:string){
    setPending(r.id);setMessage('')
    try{
      const change=await request<{enabled:boolean;name:string;title:string}>('admin/'+r.id,'PATCH',
        {enabled:r.enabled, name, title})
      setRows(old=>old.map(item=>item.id===r.id?{...item,name:change.name,title:change.title}:item))
      setEditRow(undefined)
      setMessage('报告信息已更新。')
    }catch(e){setMessage((e as Error).message)}
    finally{setPending('')}
  }
  async function upload(form:FormData){
    setUploading(true);setMessage('')
    try{
      const r=await request<{id:string;pages:number}>('admin/reports','POST',form)
      setMessage(`${r.id} 已登记（约 ${r.pages} 页），常驻管线将自动解析，可切到「解析进度」查看。`)
      setTab(2)
    }catch(e){setMessage((e as Error).message)}
    finally{setUploading(false)}
  }
  return <main className="admin">
    <div className="between"><h1>管理后台</h1><small><Database/>{config.index==='family'?'MinerU · 父子分块':config.index==='annual'?'年报 · 结构化分块':'PDF 文本基线'}</small></div>
    <div className="stats">{stats.map(([name,value])=><div key={name}><span>{name}</span><b>{value}</b></div>)}</div>
    <div className="tabs">
      <button aria-pressed={tab===0} onClick={()=>setTab(0)}><FileText/>报告管理</button>
      <button aria-pressed={tab===1} onClick={()=>setTab(1)}><SlidersHorizontal/>检索与用量</button>
      <button aria-pressed={tab===2} onClick={()=>setTab(2)}><Loader2/>解析进度</button>
    </div>
    {tab===0?<section className="panel">
      <div className="tools">
        <label className="find"><Search/><input type="search" placeholder="搜索公司、代码或报告名" value={search}
          onChange={e=>{setSearch(e.target.value);setPage(0)}}/></label>
        <select aria-label="报告年度" value={year} onChange={e=>{setYear(e.target.value);setPage(0)}}>
          <option value="">全部年度</option>{[...new Set(rows.map(r=>r.year))].map(y=><option key={y} value={y}>{y} 年</option>)}
        </select>
        <button className="upload" disabled={uploading} onClick={()=>uploadReportDialog(upload)}><FileText/>{uploading?'上传中…':'上传年报'}</button>
        <small role="status">{message||'停用后立即退出检索，保留索引与原件。'}</small>
      </div>
      <table className="reports"><thead><tr><th>公司 / 报告</th><th>年度</th><th>索引页 / 总页</th><th>向量 / 分块</th><th>已引用原页</th><th>操作</th></tr></thead>
        <tbody>{filtered.slice(page*size,(page+1)*size).map(r=><tr key={r.id}>
          <td><button className="file" onClick={()=>setPreview({row:r,page:1})}>
            <b>{r.name} <small>{r.code}</small></b><span>{r.title}</span></button></td>
          <td data-label="年度">{r.year}</td>
          <td data-label="索引页 / 总页">{r.indexed} / {r.pages}</td>
          <td data-label="向量 / 分块" className={r.vectors!==r.blocks?'incomplete':''}>{r.vectors} / {r.blocks}</td>
          <td data-label="已引用原页"><div className="citations">{r.citations.length?r.citations.map(p=>
            <button key={p} onClick={()=>setPreview({row:r,page:p})}>第 {p} 页</button>):'暂无'}</div></td>
          <td data-label="操作"><div className="row-ops">
            <button className="switch" role="switch" aria-checked={r.enabled} disabled={!!pending}
              aria-label={r.name+r.year+'年参与检索'} onClick={()=>toggle(r)}><i/>{r.enabled?'启用':'停用'}</button>
            <button className="op" aria-label={r.name+r.year+'年切片查看'} onClick={()=>openChunks(r)}><Scissors size={13}/>切片</button>
            <button className="op" onClick={()=>setEditRow(r)}>编辑</button>
            <button className="op danger" disabled={!!pending} aria-label={r.name+r.year+'年删除'}
              onClick={()=>setConfirmRow(r)}><Trash2 size={13}/>删除</button>
          </div></td>
        </tr>)}</tbody></table>
      {!filtered.length&&<div className="notice">暂无匹配报告。</div>}
      <div className="pagination"><span>共 {filtered.length} 份</span>
        <button disabled={!page} aria-label="上一页" onClick={()=>setPage(page-1)}><ChevronLeft/></button>
        {page+1} / {Math.max(1,Math.ceil(filtered.length/size))}
        <button disabled={(page+1)*size>=filtered.length} aria-label="下一页" onClick={()=>setPage(page+1)}><ChevronRight/></button></div>
    </section>:tab===1?<>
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
      </section></>:ingest?<Ingest initial={ingest}/>:<section className="panel"><p role="alert">解析管线尚未产出进度快照（服务未运行或刚启动）。</p></section>}
    {preview && <Preview report={preview.row} initial={preview.page} close={()=>setPreview(undefined)}/>}
    {chunks && <ChunksDialog row={chunks.row} data={chunks.data}
      onExpand={id=>expandChunk(chunks.row,id)} full={full}
      onCollapse={()=>setFull(undefined)}
      close={()=>{setChunks(undefined);setFull(undefined)}}/>}
    {confirmRow && <ConfirmDelete row={confirmRow} pending={!!pending}
      onConfirm={name=>remove(confirmRow,name)} close={()=>setConfirmRow(undefined)}/>}
    {editRow && <EditDialog row={editRow} pending={!!pending}
      onSave={(n,t)=>saveEdit(editRow,n,t)} close={()=>setEditRow(undefined)}/>}
    {uploading && <div className="dialog-backdrop" role="presentation"><div className="dialog card"><Loader2 className="spin" size={20}/><p>正在上传并登记报告…</p></div></div>}
  </main>
}

// 上传年报：文件+元数据表单，上传成功后由调用方切到解析进度。
function uploadReportDialog(upload:(f:FormData)=>Promise<void>){
  const input=document.createElement('input')
  input.type='file'; input.accept='application/pdf'
  input.onchange=()=>{
    const file=input.files?.[0]
    if(!file)return
    const code=window.prompt('公司代码（6 位数字）：')
    const name=window.prompt('公司名称：')
    const year=window.prompt('报告年度（如 2024）：')
    const title=window.prompt('报告标题：')
    if(!code||!name||!year||!title)return
    const form=new FormData()
    form.append('file',file); form.append('code',code.trim())
    form.append('name',name.trim()); form.append('year',year.trim()); form.append('title',title.trim())
    upload(form)
  }
  input.click()
}

function ChunksDialog({row,data,onExpand,full,onCollapse,close}:{row:Entry;data:ChunkSummary;
  onExpand:(id:string)=>Promise<void>; full?:ChunkBody; onCollapse:()=>void; close:()=>void}){
  return <div className="dialog-backdrop" role="presentation">
    <div className="dialog card wide">
      <div className="between"><h3>{row.name}（{row.code}）切片明细{row.pages>row.indexed?' · 解析进行中，以下为已完成部分':''}</h3>
        <button aria-label="关闭" onClick={close}>✕</button></div>
      <div className="stats">
        {[['切片总数',fmt(data.total_chunks)],['字符总量',fmt(data.total_chars)],
          ['平均字符',data.avg_chars],['最大 / 最小',fmt(data.max_chars)+' / '+fmt(data.min_chars)],
          ['覆盖页数',data.pages_covered]].map(([n,v])=><div key={n as string}><span>{n}</span><b>{v}</b></div>)}
      </div>
      <div className="scroll"><table>
        <thead><tr><th>页码</th><th>章节</th><th>字符数</th><th>预览（点击展开全文）</th></tr></thead>
        <tbody>{data.chunks.map(c=><tr key={c.id} className="chunk-row" tabIndex={0}
          onClick={()=>onExpand(c.id)} onKeyDown={e=>e.key==='Enter'&&onExpand(c.id)}>
          <td>{c.page}</td><td>{c.section}</td><td>{fmt(c.chars)}</td><td className="preview">{c.preview}…</td>
        </tr>)}</tbody></table></div>
      {full && <div className="chunk-full">
        <div className="between"><b>第 {full.page} 页 · {full.section}</b>
          <button aria-label="收起全文" onClick={onCollapse}>收起</button></div>
        <pre>{full.body}</pre></div>}
      <button onClick={close}>关闭</button>
    </div></div>
}

function ConfirmDelete({row,onConfirm,close,pending}:{row:Entry;onConfirm:(name:string)=>void;
  close:()=>void; pending:boolean}){
  const [text,setText]=useState('')
  return <div className="dialog-backdrop" role="presentation">
    <div className="dialog card">
      <h3>删除 {row.name} {row.year} 年报告</h3>
      <p>将级联清理索引、切片、指标与引用记录，PDF 移入回收区（30 天后再物理清理）。此操作不可撤销。</p>
      <label>输入公司名称「{row.name}」确认：<input value={text} onChange={e=>setText(e.target.value)}/></label>
      <div className="between"><button className="danger" disabled={pending||text!==row.name}
        onClick={()=>onConfirm(row.name)}>确认删除</button><button onClick={close}>取消</button></div>
    </div></div>
}

function EditDialog({row,onSave,close,pending}:{row:Entry;onSave:(name:string,title:string)=>void;
  close:()=>void; pending:boolean}){
  const [name,setName]=useState(row.name)
  const [title,setTitle]=useState(row.title)
  return <div className="dialog-backdrop" role="presentation">
    <div className="dialog card">
      <h3>编辑报告信息</h3>
      <p>公司代码 {row.code} 与年度 {row.year} 建立后锁定，仅名称与标题可改。</p>
      <label>公司名称：<input value={name} onChange={e=>setName(e.target.value)}/></label>
      <label>报告标题：<input value={title} onChange={e=>setTitle(e.target.value)}/></label>
      <div className="between"><button disabled={pending||!name.trim()||!title.trim()}
        onClick={()=>onSave(name,title)}>保存</button><button onClick={close}>取消</button></div>
    </div></div>
}
