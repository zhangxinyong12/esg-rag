export type Company = {code:string; name:string; years:number[]}
export type Report = {id:string; code:string; name:string; year:number; title:string; pages:number}
export type Fact = Report & {page:number; section:string; claim:string; quote:string}
export type Answer = {facts:Fact[]; message:string}
export type Entry = Report & {blocks:number; vectors:number; indexed:number; enabled:boolean; citations:number[]}
export type Dashboard = {
  reports:Entry[]
  models:Record<string,number>
  config:{index:string; ocr:string; embedding:string; dim:number; rerank:string; chat:string; engine:string}
  usage:{model:string;task:string;input:number;output:number;count:number;cost:number}[]
}

export async function request<T>(path:string, method='GET', data?:unknown):Promise<T> {
  let r:Response
  try {
    r = await fetch('/api/'+path, {method,cache:'no-store',
      headers:{'content-type':'application/json'}, body: data===undefined ? undefined : JSON.stringify(data)})
  } catch {
    throw new Error('连接失败，请检查本地服务后重试。')
  }
  if (r.status === 401 && path !== 'session') window.location.replace('/admin/login')
  const result = await r.json().catch(()=>null)
  if (!r.ok || !result) throw new Error(result?.detail || '请求未完成，请稍后重试。')
  return result
}
