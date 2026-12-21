'use client'
import {useState} from 'react'
import {KeyRound, Copy} from 'lucide-react'
import {request} from '@/lib/client'
import {Header} from '../../parts'

const command='docker compose exec -T api python -m src.rag.admin'
export default function Login(){
  const [code,setCode]=useState('')
  const [status,setStatus]=useState('')
  const [busy,setBusy]=useState(false)
  const [copied,setCopied]=useState(false)
  return <><Header login/><main className="login">
    <form onSubmit={async e=>{
      e.preventDefault()
      if(!code.trim() || busy)return
      setBusy(true);setStatus('')
      try{await request('session','POST',{code:code.trim()});window.location.replace('/admin')}
      catch(e){setStatus((e as Error).message);setBusy(false);setCode('')}
    }}>
      <KeyRound size={28}/><h1>管理员登录</h1>
      <p>在项目目录运行以下命令，生成一次性登录码。登录码 10 分钟内有效，登录后会话保留 8 小时。</p>
      <button type="button" className="command" onClick={async()=>{
        try{await navigator.clipboard.writeText(command);setCopied(true)}
        catch{setStatus('无法访问剪贴板，请手动复制命令。')}
      }}><code>{command}</code>{copied?'已复制':<Copy/>}</button>
      <label>一次性登录码<input autoComplete="one-time-code" type="password" required maxLength={128}
        placeholder="粘贴登录码" value={code} onChange={e=>setCode(e.target.value)}/></label>
      {status && <p role="alert">{status}</p>}
      <button disabled={!code.trim()||busy} type="submit" className="submit">{busy?'验证中…':'进入管理后台'}</button>
    </form></main></>
}
