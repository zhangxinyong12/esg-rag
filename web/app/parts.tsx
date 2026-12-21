'use client'
import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, BookOpenText, ChevronLeft, ChevronRight, ExternalLink, LogOut, Settings2, X, ZoomIn, ZoomOut } from 'lucide-react'
import { Report, request } from '@/lib/client'

export function Header({admin=false, login=false}:{admin?:boolean; login?:boolean}) {
  const [error,setError]=useState('')
  async function logout(){
    try {await request('session','DELETE'); window.location.replace('/')}
    catch {setError('退出失败，请重试')}
  }
  return <header className="mast"><div>
    <a className="brand" href="/"><svg viewBox="0 0 40 40" width="36" height="36" aria-hidden="true">
      <rect width="40" height="40" rx="12" fill="#11594d"/><path d="M6 12C13 10 17 16 19 24V32C15 26 11 25 6 25Z" fill="#b9dc92"/><path d="M34 7C22 8 17 19 21 32C24 23 36 24 34 7Z" fill="#fcfff4"/>
    </svg>青屿 <span>ESG 研究台</span></a>
    <nav>{admin || login ? <a href="/"><BookOpenText/>研究问答</a> :
      <a href="/admin"><Settings2/>管理后台<ArrowUpRight size={14}/></a>}
      {admin && <button onClick={logout}><LogOut/>{error || '退出'}</button>}</nav>
  </div></header>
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
