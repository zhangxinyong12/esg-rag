// 从仓库真实元数据生成两份产物：
//   1) web/lib/whitelist.generated.ts —— 落地页公司覆盖清单（真实可查询口径：
//      data/raw/annual/annual-registry.json 登记的年报语料）
//   2) docs/SEO-KEYWORDS.md —— 人类可读关键词清单（三章：财报业务 / 技术栈 / 交叉长尾）
// Docker 镜像的构建上下文只有 web/：读不到 data/ 时保留仓库中已提交的生成文件并正常退出，
// 因此本地构建总是以 data/ 实际内容为准，镜像构建回退到最近一次提交的清单。
// 口径说明：物流快递行业 7 家公司 2020—2025 年度报告（极兔 2023 年上市，仅 2023 起有三份）。
import fs from 'node:fs'
import path from 'node:path'

const webRoot = path.resolve(import.meta.dirname, '..')
const repoRoot = path.resolve(webRoot, '..')
const registryFile = path.join(repoRoot, 'data', 'raw', 'annual', 'annual-registry.json')

// 与 web/lib/seo.ts 的三个关键词数组保持一致（meta keywords 用合并全集）。
const BUSINESS_CORE = [
  '财报', '财报查询', '财报问答系统', '财务报告查询', '财务数据分析', '年报', '年报查询', '年报解读',
  '年度报告查询', '上市公司年报', '上市公司财务数据', '财务指标查询', '营业收入', '归母净利润',
  '扣非净利润', '研发费用', '研发投入', '员工数量', '毛利率', '资产负债率', '经营现金流',
  '每股收益', '净资产收益率', '财务报表', '合并利润表', '资产负债表', '财务指标对比',
  '物流快递行业财报', '快递公司年报', '顺丰控股年报', '圆通速递年报', '申通快递年报',
  '韵达股份年报', '德邦股份年报', '中通快递年报', '极兔速递年报',
]
const TECH_KEYWORDS = [
  'RAG', 'RAG agent', 'Agentic RAG', '检索增强生成', '智能体', 'AI 全栈', '全栈工程师',
  'LLM 应用开发', 'AI 应用架构', '智能客服', '财务 RAG', '财报问答系统', 'RAG 评测',
  'Next.js 全栈', 'FastAPI', 'pgvector', 'Langfuse',
  '混合检索', 'BM25 向量混合检索', 'RRF 融合排序', '重排模型', '查询分解', '查询改写',
  '意图路由', '引用溯源', '逐字校验', '原页复核', '幻觉抑制', '拒答策略',
  '表格解析', '财报表格解析', 'OCR 财报数字', 'SSE 流式输出', '打字机效果',
  '两阶段生成', '结构化指标直答', '指标表页码溯源', 'Langfuse 全链路追踪',
  'token 成本核算', '提示词泄露防护', 'pytest 回归', '双切片对比评测', '盲测评估',
  'RAG 幻觉怎么办', 'RAG 引用怎么溯源', '财务报表 RAG 怎么做', '多指标问题怎么拆解',
  'RAG 评测指标有哪些', 'Recall@k 怎么算', 'MRR 怎么算', 'RAG 成本怎么算',
  '大模型提示词泄露怎么防', 'SSE 流式输出怎么做', 'pgvector 混合检索怎么做',
  'Next.js 怎么接 FastAPI', 'RAG 拒答策略怎么设计',
]
const CROSS_KEYWORDS = [
  '物流行业 RAG', '快递行业 RAG', '快递行业智能客服', '物流供应链 RAG',
  '财报智能问答系统', '上市公司财报 RAG', '年报智能问答', '财务报表 RAG 实现',
  '财报问答 混合检索', '财报问答 引用溯源', '财报问答 拒答策略',
  '财务指标 结构化抽取', '年报表格解析', '年报 OCR 识别', '财报 RAG 评测',
  '快递公司财务对比问答', '多公司财报对比', '财报多指标并行问答',
  'RAG 结构化与非结构化混合', '财报数字精确问答',
]
// 指标×公司×年度长尾（千级）：指标清单 × 7 家公司 × registry 实际年度全交叉 + 问句变体。
const METRICS = ['营业收入', '归母净利润', '研发费用', '员工数量', '毛利率', '资产负债率', '经营现金流']
const COMPANIES = ['顺丰控股', '圆通速递', '申通快递', '韵达股份', '德邦股份', '中通快递', '极兔速递']
const companyLongtail = []
for (const company of COMPANIES)
  for (const metric of METRICS)
    companyLongtail.push(`${company} ${metric}`)

// Docker 构建上下文没有 data/，registry 缺失时保留已提交清单并退出，绝不让 prebuild 失败。
let registry = null
try {
  registry = JSON.parse(fs.readFileSync(registryFile, 'utf8'))
} catch {
  console.log('[seo] 未找到 annual-registry.json（如 Docker 构建上下文），保留已提交清单。')
  process.exit(0)
}

// —— 公司覆盖口径：registry 登记的年报按公司聚合年度 ——
const companies = new Map()
for (const entry of Object.values(registry)) {
  const c = companies.get(entry.code) ?? {code: entry.code, name: entry.name, years: new Set()}
  c.years.add(Number(entry.year))
  companies.set(entry.code, c)
}
const whitelistList = [...companies.values()]
  .map(c => ({code: c.code, name: c.name, years: [...c.years].sort((a, b) => a - b)}))
  .sort((a, b) => a.code.localeCompare(b.code))

// 公司 × 实际年度 × 指标 全交叉长尾 + 问句变体（千级）。
for (const c of whitelistList)
  for (const year of c.years)
    for (const metric of METRICS) {
      companyLongtail.push(`${c.name} ${year} ${metric}`)
      companyLongtail.push(`${c.name} ${year} 年${metric}是多少`)
    }
for (const company of COMPANIES)
  for (const t of ['RAG', '智能问答', '财报检索', '盲测评估'])
    companyLongtail.push(`${company} ${t}`)

const whitelistHeader = '// 由 web/scripts/generate-companies.mjs 从 annual-registry.json 自动生成，请勿手改；\n' +
  '// 这是落地页对外展示的唯一口径：物流快递行业真实可查询的公司与报告年度。语料变化时重新构建并提交更新。\n'
const whitelistBody = whitelistList
  .map(c => `  {code:${JSON.stringify(c.code)},name:${JSON.stringify(c.name)},years:[${c.years.join(',')}]},`)
  .join('\n')
fs.writeFileSync(path.join(webRoot, 'lib', 'whitelist.generated.ts'),
  `${whitelistHeader}export const WHITELIST = [\n${whitelistBody}\n]\n`)

// —— docs/SEO-KEYWORDS.md：三章组织 ——
const reportTotal = whitelistList.reduce((n, c) => n + c.years.length, 0)
const longtail = companyLongtail
const lines = [
  '# SEO 关键词清单',
  '',
  `> 由 web/scripts/generate-companies.mjs 基于 annual-registry.json 与仓库真实实现自动生成；`,
  `> 三章组织：财报业务维度 / 技术栈维度（三档颗粒度，每词对应仓库真实实现）/ 交叉长尾。`,
  `> 站点对外承诺的真实可查询范围：物流快递行业 ${whitelistList.length} 家公司 · ${reportTotal} 份年度报告 ·`,
  `> ${Math.min(...whitelistList.map(c => c.years[0]))}—${Math.max(...whitelistList.map(c => c.years.at(-1)))} 年度。`,
  '',
  '## 一、财报业务维度',
  '',
  '### 核心词',
  '',
  ...BUSINESS_CORE.map(k => `- ${k}`),
  '',
  '### 公司 × 指标 × 年度长尾',
  '',
  ...longtail.map(k => `- ${k}`),
  '',
  '## 二、技术栈维度',
  '',
  '### 第一档 宽泛核心词',
  '',
  ...TECH_KEYWORDS.slice(0, 17).map(k => `- ${k}`),
  '',
  '### 第二档 组件与技法词（对应仓库真实模块）',
  '',
  ...TECH_KEYWORDS.slice(17, 43).map(k => `- ${k}`),
  '',
  '### 第三档 问题-方案长尾（落地页技术叙事小节）',
  '',
  ...TECH_KEYWORDS.slice(43).map(k => `- ${k}`),
  '',
  '## 三、交叉长尾（技术栈 × 业务域）',
  '',
  ...CROSS_KEYWORDS.map(k => `- ${k}`),
  '',
]
const docsDir = path.join(repoRoot, 'docs')
fs.writeFileSync(path.join(docsDir, 'SEO-KEYWORDS.md'), lines.join('\n'))
console.log(`[seo] 白名单 ${whitelistList.length} 家（${reportTotal} 份）、关键词 业务${BUSINESS_CORE.length + longtail.length}+技术${TECH_KEYWORDS.length}+交叉${CROSS_KEYWORDS.length} 条。`)
