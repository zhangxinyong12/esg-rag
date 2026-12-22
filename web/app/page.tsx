import type {Metadata} from 'next'
import {FileSearch, GitCompareArrows, Waypoints, BookOpenText} from 'lucide-react'
import {WHITELIST} from '@/lib/whitelist.generated'
import {CORE_KEYWORDS, SITE_DESC, SITE_NAME, SITE_TAGLINE, SITE_URL} from '@/lib/seo'
import {Header} from './parts'

// 公司覆盖统计由生成的白名单清单推导，对外口径始终等于真实可查询范围（20 家 · 80 份）。
const companyCount = WHITELIST.length
const reportCount = WHITELIST.reduce((n,c)=>n+c.years.length,0)
const years = WHITELIST.flatMap(c=>c.years)
const span = years.length ? [Math.min(...years), Math.max(...years)] : [2022, 2025]

const features = [
  {icon: FileSearch, title: '逐字引文溯源', text: '每条回答附报告原文逐字引文，一键定位 PDF 原页，重要信息当场核对。'},
  {icon: Waypoints, title: 'RAG 全过程面板', text: '召回、重排、提示词、生成与引用校验全程可见，研究过程透明可查。'},
  {icon: GitCompareArrows, title: '多公司多年度对比', text: '跨公司、跨年度对比同一 ESG 议题的实践差异，结论一目了然。'},
  {icon: BookOpenText, title: '检索评测体系', text: '切片配对与检索评测持续量化质量，回答可靠性可度量、可改进。'},
]

const faqs = [
  {q: '如何在线查询上市公司 ESG 报告？',
   a: '打开问答系统，用中文直接提问即可，例如「贵州茅台 2025 ESG 报告中如何管理碳排放？」。系统在已收录的报告原文中检索作答，无需逐份翻阅 PDF。'},
  {q: 'ESG 问答结果可靠吗，如何溯源到报告原文？',
   a: '每条回答都附逐字引文与 PDF 原页定位，可一键查看原页核对；回答仅依据已启用的年度报告生成，并经引用校验环节剔除无出处的内容。'},
  {q: '收录哪些公司的哪些年度报告？',
   a: `覆盖 ${companyCount} 家沪深300成分公司 ${span[0]}—${span[1]} 年度报告中的 ESG 报告、可持续发展报告与社会责任报告，共 ${reportCount} 份中文全文，覆盖清单见下方公司列表。`},
  {q: '支持多公司多年度对比吗？',
   a: '支持。可同时筛选多家公司与多个年度，对比不同公司在双碳、碳排放、碳中和、公司治理等 ESG 议题上的实践差异。'},
]

export const metadata: Metadata = {
  title: `${SITE_NAME} — ${SITE_TAGLINE}`,
  description: SITE_DESC,
  keywords: CORE_KEYWORDS,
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
     operatingSystem: 'Web', description: SITE_DESC, inLanguage: 'zh-CN', keywords: CORE_KEYWORDS.join(' '),
     featureList: ['逐字引文溯源到 PDF 原页', 'RAG 检索全过程面板', '多公司多年度对比', '检索与切片配对评测'],
     offers: {'@type': 'Offer', price: '0', priceCurrency: 'CNY'}},
  ],
}

export default function Landing(){
  return <>
    <Header login/>
    <main className="landing">
      <div className="scenery" aria-hidden="true"/>
      <section className="hero">
        <h1>A股上市公司 <span>ESG 报告</span> 智能问答研究台</h1>
        <p>针对精选 {companyCount} 家沪深300成分公司的年度报告、可持续发展报告与社会责任报告，用中文提问即可获得逐字溯源到 PDF 原页的研究回答。</p>
        <p className="stats">{companyCount} 家公司 · {reportCount} 份中文报告 · {span[0]}—{span[1]} 年度</p>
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
        <p>覆盖白名单精选的 {companyCount} 家沪深300成分公司 {span[0]}—{span[1]} 四个报告年度，共 {reportCount} 份中文全文，
          含年度报告、可持续发展报告（ESG 报告）与社会责任报告。无论是碳排放与双碳议题、公司治理与 ESG 披露细节，
          还是跨年度年报解读，都可以直接向问答系统提问，检索引擎在报告原文中定位依据，并给出可核对的逐字引文。</p>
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
      <footer><BookOpenText/>回答仅依据已启用的报告生成，重要信息请核对 PDF 原页。</footer>
    </main>
    <script type="application/ld+json" dangerouslySetInnerHTML={{__html: JSON.stringify(jsonLd)}}/>
  </>
}
