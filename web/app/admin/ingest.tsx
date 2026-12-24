'use client'
import {useEffect, useState} from 'react'
import {CircleAlert, Loader2, RefreshCw} from 'lucide-react'
import {IngestReport, IngestStatus, request} from '@/lib/client'

const badge:Record<string,string> = {'已入库':'ok','已提交':'done','解析中':'busy','待提交':'idle'}
const STATUS_LABEL:Record<string,string> = {'已入库':'已入库','已提交':'解析完成待入库','解析中':'解析中','待提交':'待提交'}

export default function Ingest({initial}:{initial:IngestStatus}){
  const [data,setData]=useState(initial)
  const [error,setError]=useState('')
  const [at,setAt]=useState(Date.now())
  useEffect(()=>{
    const timer=setInterval(async()=>{
      try{ setData(await request<IngestStatus>('admin/ingest-status')); setError(''); setAt(Date.now()) }
      catch(e){ setError((e as Error).message) }
    }, 30000)
    return ()=>clearInterval(timer)
  },[])
  const q=data.queue
  const cards=[['已提交部分',q.submitted],['解析中',q.parsing],['解析完成',q.done],['失败',q.failed],['降优先级排队',q.deferred]]
  return <section className="panel ingest" aria-label="年报解析进度">
    <div className="between">
      <h2>解析进度</h2>
      <small className="between">
        <span className={'dot'+(data.service.running?'':' down')} aria-hidden/>
        {data.service.running ? '管线运行中' : '管线心跳丢失'} · 更新于 {data.service.updated_at?.slice(11,19) || '—'}
        {error && <span role="alert" className="between"><CircleAlert size={13}/>{error}</span>}
        <RefreshCw size={13} aria-hidden/>
      </small>
    </div>
    <div className="stats">{cards.map(([name,value])=><div key={name as string}><span>{name}</span><b>{value as number}</b></div>)}</div>
    <div className="scroll"><table className="reports ingest-rows">
      <thead><tr><th>公司 / 报告</th><th>状态</th><th>解析进度</th><th>已入库页 / 估算</th><th>切片</th></tr></thead>
      <tbody>{data.reports.map((r:IngestReport)=><tr key={r.rid}>
        <td><b>{r.title}</b><span>{r.code} · {r.year} 年 · {r.parts} 部分{r.failed ? ` · 失败 ${r.failed}` : ''}</span></td>
        <td data-label="状态"><span className={'pill '+ (badge[r.status]||'idle')}>
          {r.status==='解析中' && <Loader2 className="spin" size={12} aria-hidden/>}
          {STATUS_LABEL[r.status] || r.status}</span></td>
        <td data-label="进度"><progress max={1} value={r.progress} aria-label={`解析进度 ${(r.progress*100).toFixed(0)}%`}/>
          <small>{(r.progress*100).toFixed(0)}%</small></td>
        <td data-label="页数">{r.pages_done} / {r.pages_est}</td>
        <td data-label="切片">{r.chunks}</td>
      </tr>)}</tbody></table></div>
    {!data.reports.length && <div className="notice">暂无解析任务。</div>}
    <small className="notice">页面每 30 秒自动刷新，最后刷新 {new Date(at).toLocaleTimeString('zh-CN')}。</small>
  </section>
}
