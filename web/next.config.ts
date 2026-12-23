import type { NextConfig } from 'next'

const config: NextConfig = {
  output: 'standalone',
  poweredByHeader: false,
  // 流式回答（/api/ask/stream）需要逐块透传：内置 gzip 会缓冲 SSE，禁用之。
  compress: false,
  async headers() {
    return [{source: '/:path*', headers: [
      {key:'X-Content-Type-Options', value:'nosniff'},
      {key:'Referrer-Policy', value:'same-origin'},
      {key:'Content-Security-Policy', value:"frame-ancestors 'none'; object-src 'none'; base-uri 'self'"},
    ]}]
  },
}
export default config
