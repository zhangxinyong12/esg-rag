import type { Metadata } from 'next'
import './style.css'
export const metadata: Metadata = {title:'青屿 · ESG 研究台', description:'带有原页证据的中文 ESG 报告问答'}
export default function Root({children}:{children:React.ReactNode}) {
  return <html lang="zh-CN"><body>{children}</body></html>
}
