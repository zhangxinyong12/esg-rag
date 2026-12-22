// 站点级 SEO 常量：落地页元数据、JSON-LD 与 sitemap/robots 共用。
// 公司名×年份长尾词由 web/scripts/generate-companies.mjs 从真实元数据生成，输出到 docs/SEO-KEYWORDS.md。
export const SITE_NAME = '青屿 ESG 研究台'
export const SITE_TAGLINE = 'A股上市公司 ESG 报告智能问答与检索平台'
// 口径与 lib/whitelist.generated.ts 保持一致：真实可查询范围仅 20 家公司 · 80 份报告 · 2022—2025 年度。
export const SITE_DESC =
  '面向沪深300白名单精选 20 家上市公司的 ESG 报告智能问答平台：覆盖 2022—2025 四个报告年度共 80 份中文全文，' +
  '回答逐字引用报告原文并定位 PDF 原页，支持多公司多年度对比与 RAG 全过程展示。'
// 公网部署时设置 SITE_URL（构建期经 Dockerfile ARG 注入），sitemap、robots 与 OG 的绝对地址随之更新。
export const SITE_URL = process.env.SITE_URL ?? 'http://127.0.0.1:3000'
// sitemap lastmod 使用固定内容日期而非构建时间：每次重建不应向搜索引擎声明全站更新。
export const CONTENT_UPDATED = '2026-12-23'

// 核心词进入 <meta name="keywords"> 与 JSON-LD；正文中的长尾词织入落地页文案与公司覆盖列表。
export const CORE_KEYWORDS = [
  'ESG', 'ESG报告', 'ESG报告查询', 'ESG问答系统', 'ESG数据平台', '沪深300 ESG', 'A股ESG', '上市公司ESG报告',
  '可持续发展报告', '社会责任报告', 'ESG披露', 'ESG评级', '双碳', '碳排放', '碳中和', '年报解读',
  'ESG报告在线查询', 'ESG报告检索', 'ESG报告解读', 'ESG研究', 'ESG智能问答', '中文ESG报告',
  '上市公司可持续发展报告', '上市公司社会责任报告', 'ESG报告原文', 'ESG报告溯源', '年报查询', '年度报告查询',
  '公司ESG表现', 'ESG治理', 'ESG实践', 'ESG措施', 'ESG议题', 'ESG指标',
]
