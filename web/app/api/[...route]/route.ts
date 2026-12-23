import { backend } from '@/lib/server'

// 同源代理只接受明确的业务路径，管理权限由 Python 在每次访问时复核。
const routes: Record<string,RegExp> = {
  GET: /^(health|catalog|admin|reports\/\d{1,24}\/(pdf|pages\/[1-9]\d{0,4}))$/,
  POST: /^(ask|ask\/stream|session)$/,
  DELETE: /^session$/,
  PATCH: /^admin\/\d{1,24}$/,
}

async function handle(req: Request, context: {params:Promise<{route:string[]}>}) {
  const path = (await context.params).route.join('/')
  const method = req.method
  const fail = (detail:string, status:number) => Response.json({detail}, {status})
  if (!routes[method]?.test(path)) return fail('请求路径无效。',404)
  const host = req.headers.get('host')
  if (!host || !/^(127\.0\.0\.1|localhost)(:\d+)?$/.test(host)) return fail('仅允许本机访问。',403)
  const headers = new Headers()
  let body: string | undefined
  if (method !== 'GET') {
    if (req.headers.get('origin') !== 'http://'+host) return fail('请从本机应用操作。',403)
    if (method !== 'DELETE') {
      if (!req.headers.get('content-type')?.startsWith('application/json')) return fail('需要 JSON。',415)
      if (!req.headers.has('content-length') || Number(req.headers.get('content-length')) > 8192)
        return fail('请求过长。',413)
      body = await req.text()
      if (body.length > 8192) return fail('请求过长。',413)
      headers.set('content-type','application/json')
    }
  }
  if (path.endsWith('/pdf') && req.headers.has('range')) headers.set('range',req.headers.get('range')!)
  try {
    // 流式回答透传客户端中断信号：浏览器取消提问时后端随即中止上游合成。
    const r = await backend(path,{method, headers, body, signal: path==='ask/stream' ? req.signal : undefined})
    const out = new Headers({'Cache-Control':'private, no-store'})
    for (const name of ['content-type','content-disposition','content-range','accept-ranges','set-cookie']) {
      const value = r.headers.get(name)
      if (value) out.set(name,value)
    }
    return new Response(r.body,{status:r.status,headers:out})
  } catch {
    return fail('本机研究服务暂时没有响应，请稍后再试。',503)
  }
}
export { handle as GET, handle as POST, handle as PATCH, handle as DELETE }
