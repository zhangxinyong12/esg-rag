// 从仓库真实元数据（data/metadata/downloads_*.json）生成两份产物：
//   1) web/lib/companies.generated.ts —— 落地页公司覆盖清单（构建期静态数据）
//   2) docs/SEO-KEYWORDS.md —— 人类可读关键词清单（核心词 × 公司词 × 公司×年度词）
// Docker 镜像的构建上下文只有 web/：读不到 data/ 时保留仓库中已提交的生成文件并正常退出，
// 因此本地构建总是以 data/ 实际内容为准，镜像构建回退到最近一次提交的清单。
// 关键词模板如需调整，请同步修改 docs/SEO-KEYWORDS.md 的生成逻辑与落地页文案。
import fs from 'node:fs'
import path from 'node:path'

const webRoot = path.resolve(import.meta.dirname, '..')
const repoRoot = path.resolve(webRoot, '..')
// 披露年（downloads 文件名）：2023—2026 年披露的报告，报告年度跨 2022—2025。
const PERIODS = [2023, 2024, 2025, 2026]
// 与 web/lib/seo.ts 的 CORE_KEYWORDS 保持一致。
const CORE_KEYWORDS = [
  'ESG', 'ESG报告', 'ESG报告查询', 'ESG问答系统', 'ESG数据平台', '沪深300 ESG', 'A股ESG', '上市公司ESG报告',
  '可持续发展报告', '社会责任报告', 'ESG披露', 'ESG评级', '双碳', '碳排放', '碳中和', '年报解读',
  'ESG报告在线查询', 'ESG报告检索', 'ESG报告解读', 'ESG研究', 'ESG智能问答', '中文ESG报告',
  '上市公司可持续发展报告', '上市公司社会责任报告', 'ESG报告原文', 'ESG报告溯源', '年报查询', '年度报告查询',
  '公司ESG表现', 'ESG治理', 'ESG实践', 'ESG措施', 'ESG议题', 'ESG指标',
]

const byCode = new Map()
for (const period of PERIODS) {
  const file = path.join(repoRoot, 'data', 'metadata', `downloads_${period}.json`)
  if (!fs.existsSync(file)) continue
  for (const item of Object.values(JSON.parse(fs.readFileSync(file, 'utf8')))) {
    if (!item.sec_code || item.name_pending) continue
    const entry = byCode.get(item.sec_code) ?? {code: item.sec_code, name: item.sec_name, years: new Set()}
    entry.years.add(Number(item.report_period))
    byCode.set(item.sec_code, entry)
  }
}

if (!byCode.size) {
  console.log('[seo] 未找到 data/metadata/downloads_*.json（如 Docker 构建上下文），保留已提交的生成清单。')
  process.exit(0)
}

const companies = [...byCode.values()]
  .map(c => ({code: c.code, name: c.name, years: [...c.years].sort((a, b) => a - b)}))
  .sort((a, b) => a.code.localeCompare(b.code))

const header = '// 由 web/scripts/generate-companies.mjs 从 data/metadata/downloads_*.json 自动生成，请勿手改；\n' +
  '// 元数据变化时重新运行 `npm run build`（或 `node scripts/generate-companies.mjs`）并提交更新。\n'
const body = companies
  .map(c => `  {code:${JSON.stringify(c.code)},name:${JSON.stringify(c.name)},years:[${c.years.join(',')}]},`)
  .join('\n')
fs.writeFileSync(path.join(webRoot, 'lib', 'companies.generated.ts'),
  `${header}export const COMPANIES = [\n${body}\n]\n`)

const companyKeywords = c => [`${c.name}ESG报告`, `${c.name}ESG评级`, `${c.name}可持续发展报告`, `${c.name}社会责任报告`]
const yearKeywords = c => c.years.map(y => `${c.name} ${y} ESG报告`)
const coreCount = CORE_KEYWORDS.length
const companyCount = companies.length * 4  // 每家公司 4 个模板词
const yearCount = companies.reduce((n, c) => n + c.years.length, 0)
const total = coreCount + companyCount + yearCount

const lines = [
  '# SEO 关键词清单',
  '',
  `> 由 web/scripts/generate-companies.mjs 基于仓库真实元数据（data/metadata/downloads_*.json）自动生成；`,
  `> 核心词与 web/lib/seo.ts 保持一致。共 ${total} 条：核心词 ${coreCount}、公司词 ${companyCount}、公司×年度词 ${yearCount}。`,
  '',
  '## 核心词',
  '',
  ...CORE_KEYWORDS.map(k => `- ${k}`),
  '',
  '## 公司词',
  '',
  ...companies.map(c => `- **${c.name}（${c.code}）**：${companyKeywords(c).join('、')}`),
  '',
  '## 公司×年度词',
  '',
  ...companies.map(c => `- **${c.name}**：${yearKeywords(c).join('、')}`),
  '',
]
const docsDir = path.join(repoRoot, 'docs')
if (fs.existsSync(docsDir)) fs.writeFileSync(path.join(docsDir, 'SEO-KEYWORDS.md'), lines.join('\n'))
console.log(`[seo] 生成公司清单 ${companies.length} 家、关键词 ${total} 条。`)
