import type {MetadataRoute} from 'next'
import {SITE_URL} from '@/lib/seo'

// 站点全公开：仅禁止抓取 /api 同源代理；sitemap 指向公开页清单。
export default function robots(): MetadataRoute.Robots {
  return {
    rules: [{userAgent: '*', allow: '/', disallow: '/api'}],
    sitemap: `${SITE_URL}/sitemap.xml`,
  }
}
