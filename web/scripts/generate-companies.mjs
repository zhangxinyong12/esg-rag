// 从仓库真实元数据生成两份产物：
//   1) web/lib/whitelist.generated.ts —— 落地页公司覆盖清单（真实可查询口径：
//      data/whitelist/000300.csv 圈定公司 × data/rag80.csv 登记的报告年度）
//   2) docs/SEO-KEYWORDS.md —— 人类可读关键词清单（登记表口径，仅供所有者站外投放使用）
// Docker 镜像的构建上下文只有 web/：读不到 data/ 时保留仓库中已提交的生成文件并正常退出，
// 因此本地构建总是以 data/ 实际内容为准，镜像构建回退到最近一次提交的清单。
// 口径警告：登记表（downloads_*.json，296 家/1015 份）不代表可查询范围，禁止出现在公开页面；
// 公开页面只允许使用白名单口径（20 家/80 份）。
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

// CSV 仅取前几列（代码/名称/年度），各列本身不含半角逗号，直接切分即可。
const readCsv = file => fs.readFileSync(file, 'utf8').trim().split(/\r?\n/).slice(1).map(line => line.split(','))

// —— 真实可查询口径：白名单圈定的公司 × rag80 登记的报告年度 ——
// Docker 构建上下文没有 data/，文件缺失时保留已提交清单并退出，绝不让 prebuild 失败。
const whitelistFile = path.join(repoRoot, 'data', 'whitelist', '000300.csv')
const rag80File = path.join(repoRoot, 'data', 'rag80.csv')
if (!fs.existsSync(whitelistFile) || !fs.existsSync(rag80File)) {
  console.log('[seo] 未找到 data/whitelist/000300.csv 或 data/rag80.csv（如 Docker 构建上下文），保留已提交的生成清单。')
  process.exit(0)
}
const whitelist = new Map(
  readCsv(whitelistFile).map(([code, name]) => [code, {code, name, years: new Set()}]))
for (const [code, , year] of readCsv(rag80File)) {
  const entry = whitelist.get(code)
  const y = Number(year)
  if (entry && y) entry.years.add(y)
}

if (!whitelist.size) {
  console.log('[seo] 白名单与报告清单交集为空，保留已提交的生成清单。')
  process.exit(0)
}

const whitelistList = [...whitelist.values()]
  .filter(c => c.years.size)  // 只保留 rag80 中真实登记了报告的公司，得到可查询口径
  .map(c => ({code: c.code, name: c.name, years: [...c.years].sort((a, b) => a - b)}))
  .sort((a, b) => a.code.localeCompare(b.code))

const whitelistHeader = '// 由 web/scripts/generate-companies.mjs 从 data/whitelist/000300.csv × data/rag80.csv 自动生成，请勿手改；\n' +
  '// 这是落地页对外展示的唯一口径：真实可查询的公司与报告年度。元数据变化时重新运行 `npm run build` 并提交更新。\n'
const whitelistBody = whitelistList
  .map(c => `  {code:${JSON.stringify(c.code)},name:${JSON.stringify(c.name)},years:[${c.years.join(',')}]},`)
  .join('\n')
fs.writeFileSync(path.join(webRoot, 'lib', 'whitelist.generated.ts'),
  `${whitelistHeader}export const WHITELIST = [\n${whitelistBody}\n]\n`)

// —— 登记表口径（仅用于 docs 关键词清单）：report_period 缺失的条目与 name_pending 一样跳过，避免出现「0 年度」。——
const registry = new Map()
for (const period of PERIODS) {
  const file = path.join(repoRoot, 'data', 'metadata', `downloads_${period}.json`)
  if (!fs.existsSync(file)) continue
  for (const item of Object.values(JSON.parse(fs.readFileSync(file, 'utf8')))) {
    if (!item.sec_code || item.name_pending || !item.report_period) continue
    const entry = registry.get(item.sec_code) ?? {code: item.sec_code, name: item.sec_name, years: new Set()}
    entry.years.add(Number(item.report_period))
    registry.set(item.sec_code, entry)
  }
}

const companies = [...registry.values()]
  .map(c => ({code: c.code, name: c.name, years: [...c.years].sort((a, b) => a - b)}))
  .sort((a, b) => a.code.localeCompare(b.code))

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
  `> 口径注意：本清单为登记表全量口径（${companies.length} 家 / ${yearCount} 份），仅供所有者站外投放使用；`,
  `> 站点公开承诺的真实可查询范围仅为白名单口径（${whitelistList.length} 家公司 · ${whitelistList.reduce((n, c) => n + c.years.length, 0)} 份报告 · ${whitelistList[0].years[0]}—${whitelistList[0].years.at(-1)} 年度），`,
  '> 公开页面禁止使用登记表口径。',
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
console.log(`[seo] 生成白名单清单 ${whitelistList.length} 家（${whitelistList.reduce((n, c) => n + c.years.length, 0)} 份）、关键词 ${total} 条。`)
