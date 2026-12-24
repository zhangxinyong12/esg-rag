import type {Metadata} from 'next'
import {FileSearch, Waypoints, Table2, Route, GitCompareArrows, BookOpenText} from 'lucide-react'
import {WHITELIST} from '@/lib/whitelist.generated'
import {BUSINESS_KEYWORDS, CROSS_KEYWORDS, SITE_DESC, SITE_NAME, SITE_TAGLINE, SITE_URL, TECH_KEYWORDS} from '@/lib/seo'
import {Header, SiteFooter} from './parts'

// 公司覆盖统计由生成的白名单清单推导，对外口径始终等于真实可查询范围
// （物流快递行业 7 家公司 · 2020—2025 年度报告 38 份）。
const companyCount = WHITELIST.length
const reportCount = WHITELIST.reduce((n,c)=>n+c.years.length,0)
const years = WHITELIST.flatMap(c=>c.years)
const span = years.length ? [Math.min(...years), Math.max(...years)] : [2020, 2025]

const features = [
  {icon: Table2, title: '财务指标直答', text: '营业收入、净利润、员工数量等标准指标直接返回精确值与 PDF 页码引用，不经生成环节、零幻觉。'},
  {icon: FileSearch, title: '逐字引文溯源', text: '叙述性回答附报告原文逐字引文，一键定位 PDF 原页，重要信息当场核对。'},
  {icon: Route, title: '意图路由与查询分解', text: '安全层先识别问题意图，多指标问题自动拆分为子查询分别检索，再合成完整回答。'},
  {icon: Waypoints, title: 'RAG 全过程面板', text: '路由、分解、召回、重排、提示词、生成与引用校验全程可见，debug 模式透明可查。'},
]

const techStory = [
  {title: '混合检索：BM25 + pgvector 向量 + RRF 融合',
   text: '中文双字词 BM25（GIN 辅助）与 1024 维向量精确余弦两路召回，倒数排名融合（RRF k=60）合并排序，同页去重后按对比范围轮流取证。',
   evidence: '实现见 src/rag/search.py，评测 Recall@5/10 = 1.00/1.00、MRR 0.92（data/rag_eval.jsonl 50 题实测）'},
  {title: '重排与查询分解',
   text: 'qwen3-rerank 对候选池重排提升精度；多指标问题由查询规划器拆解为子问题分别检索，3×3 秒超时回退单路检索。',
   evidence: '实现见 src/rag/decompose.py 与 bailian 重排通道；分解重试参数见 tests/test_decompose.py'},
  {title: '逐字校验、原页复核与拒答策略',
   text: '每条结论经逐字比对与原页复核双重校验，无出处内容直接剔除；证据不足时如实拒答，意图路由层拦截主题外问题。',
   evidence: '实现见 src/rag/search.py grounded 与 routing 校验层，行为由 tests/test_rag.py 用例锁定'},
  {title: '结构化指标直答 + RAG 叙述双路径',
   text: '年报第二节标准指标抽取入结构化指标表，指标类问题直接查表返回精确值与页码（毫秒级零成本）；叙述性问题走 RAG 管线生成。',
   evidence: '原型验证：直答 351ms/0 次调用，覆盖 RAG 召回竞争导致的缺失指标，见 scripts/annual/dual_path.py'},
  {title: 'SSE 流式输出与打字机效果',
   text: '问答管线以 stage → citations → delta → done 事件流式输出，前端打字机呈现，过程事件与引用先于正文到达。',
   evidence: '实现见 src/rag/api.py ask/stream 端点与 web /qa 流式前端，事件序列由 tests/test_ask_stream.py 锁定'},
  {title: 'Langfuse 全链路追踪与成本核算',
   text: '每次问答上送 trace 与 GENERATION 观测（token 用量、模型名），按录入定价自动核算每次成本，降优先级排队不影响追踪完整性。',
   evidence: 'Langfuse v3 自托管，实测单次问答全链路 ≈0.0125 元，定价定义见 Langfuse 模型配置'},
]

const faqs = [
  {q: '如何在线查询上市公司年报财务数据？',
   a: '打开问答系统，用中文直接提问即可，例如「圆通速递 2024 和 2025 年营业收入、净利润分别是多少」。财务指标直接返回精确值与 PDF 页码，叙述性问题在年报原文中检索作答，无需逐份翻阅 PDF。'},
  {q: '财报问答结果可靠吗，如何溯源到报告原文？',
   a: '财务指标走结构化直答路径，精确值直接来自年报原文并附 PDF 页码；叙述性回答附逐字引文与原页定位，可一键核对；所有回答均经引用校验，无出处内容会被剔除。'},
  {q: '收录哪些公司的哪些年度报告？',
   a: `覆盖物流快递行业 ${companyCount} 家上市公司 ${span[0]}—${span[1]} 年度报告共 ${reportCount} 份中文全文（顺丰控股、圆通速递、申通快递、韵达股份、德邦股份、中通快递、极兔速递），覆盖清单见下方公司列表。`},
  {q: '支持多公司多年度财务对比吗？',
   a: '支持。可同时筛选多家公司与多个年度，对比营业收入、净利润、研发投入、员工规模等财务指标的年度变化与公司间差异。'},
]

export const metadata: Metadata = {
  title: `${SITE_NAME} — ${SITE_TAGLINE}`,
  description: SITE_DESC,
  keywords: [...BUSINESS_KEYWORDS, ...TECH_KEYWORDS, ...CROSS_KEYWORDS],
  openGraph: {
    title: `${SITE_NAME} — ${SITE_TAGLINE}`,
    description: SITE_DESC,
    url: SITE_URL,
    siteName: SITE_NAME,
    locale: 'zh_CN',
    type: 'website',
    images: [{url: `${SITE_URL}/landscape.svg`}],
  },
}

const jsonLd = {
  '@context': 'https://schema.org',
  '@graph': [
    {'@type': 'WebSite', name: SITE_NAME, url: SITE_URL, description: SITE_DESC, inLanguage: 'zh-CN'},
    {'@type': 'WebApplication', name: SITE_NAME, url: SITE_URL, applicationCategory: 'BusinessApplication',
     operatingSystem: 'Web', description: SITE_DESC, inLanguage: 'zh-CN',
     keywords: [...BUSINESS_KEYWORDS, ...TECH_KEYWORDS, ...CROSS_KEYWORDS].join(' '),
     featureList: ['财务指标结构化直答（精确值+页码溯源）', '逐字引文溯源到 PDF 原页',
       '意图路由与多指标查询分解', 'RAG 全过程 debug 面板', 'Langfuse 全链路追踪与成本核算',
       'BM25+向量+RRF 混合检索', 'qwen3-rerank 重排', 'SSE 流式输出'],
     offers: {'@type': 'Offer', price: '0', priceCurrency: 'CNY'}},
  ],
}

export default function Landing(){
  return <>
    <Header login/>
    <main className="landing">
      <div className="scenery" aria-hidden="true"/>
      <section className="hero">
        <h1>上市公司<span>年度报告</span>财报问答研究台</h1>
        <p>覆盖物流快递行业 {companyCount} 家上市公司 {span[0]}—{span[1]} 年度报告共 {reportCount} 份中文全文：财务指标精确直答，叙述问题逐字溯源到 PDF 原页。</p>
        <p className="stats">{companyCount} 家公司 · {reportCount} 份年报 · {span[0]}—{span[1]} 年度</p>
        <a className="submit cta" href="/qa">进入问答系统</a>
      </section>
      <section className="features">
        <h2>功能亮点</h2>
        <div className="cards">
          {features.map(({icon:Icon,title,text})=><article className="card" key={title}>
            <span><i><Icon/></i>{title}</span>{text}
          </article>)}
        </div>
      </section>
      <section className="scope">
        <h2>收录范围</h2>
        <p>覆盖物流快递行业 {companyCount} 家上市公司 {span[0]}—{span[1]} 六个报告年度，共 {reportCount} 份年度报告中文全文。
          无论是营业收入、净利润、研发投入、员工规模等标准财务指标，还是经营策略、风险管理、公司治理等叙述性议题，
          都可以直接向问答系统提问：指标走结构化直答，叙述走 RAG 检索管线，均给出可核对的页码引用与逐字引文。</p>
      </section>
      <section className="tech">
        <h2>技术实现（面向工程师）</h2>
        <p className="tech-lead">本项目同时是一份可检索、可验证的 RAG 工程实践样本：下面每个小节对应仓库中真实存在的模块与测试。</p>
        <div className="tech-grid">
          {techStory.map(item=><article className="tech-card" key={item.title}>
            <h3>{item.title}</h3>
            <p>{item.text}</p>
            <p className="tech-evidence">{item.evidence}</p>
          </article>)}
        </div>
        <p className="tech-stack">技术栈：Next.js 全栈（App Router + SSE）· FastAPI · PostgreSQL + pgvector ·
          MinerU VLM 财报表格解析 · qwen3 系列模型（嵌入/重排/生成）· Langfuse v3 自托管 · pytest 回归 · 盲测评估集</p>
      </section>
      <section className="coverage">
        <h2>公司覆盖</h2>
        <p className="chips">{WHITELIST.map(c=>
          <a href="/qa" key={c.code} title={`${c.name}（${c.code}）· ${c.years.join('、')} 年度`}>{c.name}</a>)}</p>
      </section>
      <section className="faq">
        <h2>常见问题</h2>
        {faqs.map(item=><div key={item.q}><h3>{item.q}</h3><p>{item.a}</p></div>)}
      </section>
      <SiteFooter/>
    </main>
    <script type="application/ld+json" dangerouslySetInnerHTML={{__html: JSON.stringify(jsonLd)}}/>
  </>
}
