import { backend } from '@/lib/server'

// 同源代理只接受明确的业务路径，管理权限由 Python 在每次访问时复核。
const routes: Record<string,RegExp> = {
  GET: /^(health|catalog|admin|admin\/ingest-status|reports\/\d{1,24}\/(pdf|pages\/[1-9]\d{0,4})|admin\/reports\/\d{1,24}\/chunks(\/\d{1,15})?)$/,
  POST: /^(ask|ask\/stream|session|admin\/reports)$/,
  DELETE: /^(session|admin\/reports\/\d{1,24})$/,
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
  let body: string | ArrayBuffer | undefined
  if (method !== 'GET') {
    if (req.headers.get('origin') !== 'http://'+host) return fail('请从本机应用操作。',403)
    if (path === 'admin/reports') {
      // 年报上传：multipart 原样转发（大小与格式校验在后端）。
      headers.set('content-type', req.headers.get('content-type') || '')
      if (Number(req.headers.get('content-length') || 0) > 105 * 1024 * 1024)
        return fail('文件超过 100MB 上限。',413)
      body = await req.arrayBuffer()
    } else if (method !== 'DELETE') {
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
  } catch (e) {
    console.error('[proxy]', path, String(e), (e as Error).cause)
    return fail('本机研究服务暂时没有响应，请稍后再试。',503)
  }
}
export { handle as GET, handle as POST, handle as PATCH, handle as DELETE }
