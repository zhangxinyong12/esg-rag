import type { Metadata } from 'next'
import './style.css'
export const metadata: Metadata = {title:'财报研究台', description:'带有原页证据与页码引用的上市公司年报财报问答'}
export default function Root({children}:{children:React.ReactNode}) {
  return <html lang="zh-CN"><body>{children}</body></html>
}
