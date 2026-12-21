import 'server-only'
import { cookies } from 'next/headers'

export async function backend(path: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers)
  const session = (await cookies()).get('esg_session')?.value
  if (session && /^[a-zA-Z0-9_-]{43}$/.test(session)) headers.set('cookie', 'esg_session='+session)
  return fetch('http://api:8000/'+path, {
    ...options, headers, cache:'no-store', redirect:'error',
    signal: AbortSignal.timeout(path === 'ask' ? 150000 : 25000),
  })
}
