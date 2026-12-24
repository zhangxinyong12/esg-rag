import {redirect} from 'next/navigation'
import {backend} from '@/lib/server'
import {Header} from '../parts'
import Reports from './reports'

export default async function Admin(){
  const [response, ingest] = await Promise.all([
    backend('admin').catch(()=>null),
    backend('admin/ingest-status').catch(()=>null),
  ])
  if(response?.status===401)redirect('/admin/login')
  if(!response?.ok)return <><Header login/><main className="admin"><p role="alert">暂时无法读取管理数据，请稍后刷新。</p></main></>
  const ingestStatus = ingest?.ok ? await ingest.json() : null
  return <><Header admin/><Reports initial={await response.json()} ingest={ingestStatus}/></>
}
