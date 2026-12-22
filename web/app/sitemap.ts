import type {MetadataRoute} from 'next'
import {CONTENT_UPDATED, SITE_URL} from '@/lib/seo'

// 公开页列入 sitemap；问答应用 /qa 全站公开，一并收录。
// lastmod 用固定内容日期（lib/seo.ts 的 CONTENT_UPDATED），不随构建时间漂移。
export default function sitemap(): MetadataRoute.Sitemap {
  const lastModified = new Date(CONTENT_UPDATED)
  return [
    {url: `${SITE_URL}/`, changeFrequency: 'monthly', priority: 1, lastModified},
    {url: `${SITE_URL}/qa`, changeFrequency: 'monthly', priority: 0.8, lastModified},
  ]
}
