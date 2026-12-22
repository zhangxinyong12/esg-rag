'use client'
import {useState} from 'react'
import {KeyRound} from 'lucide-react'
import {request} from '@/lib/client'
import {Header} from '../../parts'

// 只展示密码输入：固定密码为主通道；服务器签发的一次性应急码可粘贴到同一输入框。
export default function Login(){
  const [password,setPassword]=useState('')
  const [status,setStatus]=useState('')
  const [busy,setBusy]=useState(false)
  return <><Header login/><main className="login">
    <form onSubmit={async e=>{
      e.preventDefault()
      if(!password||busy)return
      setBusy(true);setStatus('')
      try{await request('session','POST',{password});window.location.replace('/admin')}
      catch(e){setStatus((e as Error).message);setBusy(false);setPassword('')}
    }}>
      <KeyRound size={28}/><h1>管理员登录</h1>
      <p>输入管理员密码进入管理后台。</p>
      <label>管理员密码<input autoComplete="current-password" type="password" required maxLength={128}
        placeholder="管理员密码" value={password} onChange={e=>setPassword(e.target.value)}/></label>
      {status && <p role="alert">{status}</p>}
      <button disabled={!password||busy} type="submit" className="submit">{busy?'验证中…':'进入管理后台'}</button>
    </form></main></>
}
