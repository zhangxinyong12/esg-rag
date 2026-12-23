import 'server-only'
import { cookies } from 'next/headers'

// 后端源可在本地端到端联调时用 API_ORIGIN 覆盖（缺省为 compose 内的服务名）。
const origin = process.env.API_ORIGIN || 'http://api:8000'

export async function backend(path: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers)
  const session = (await cookies()).get('esg_session')?.value
  if (session && /^[a-zA-Z0-9_-]{43}$/.test(session)) headers.set('cookie', 'esg_session='+session)
  const timeout = AbortSignal.timeout(path === 'ask' || path === 'ask/stream' ? 150000 : 25000)
  return fetch(origin+'/'+path, {
    ...options, headers, cache:'no-store', redirect:'error',
    // 流式回答透传客户端断开信号，让后端及时中止上游；与绝对超时取先到者。
    signal: options.signal ? AbortSignal.any([options.signal, timeout]) : timeout,
  })
}
