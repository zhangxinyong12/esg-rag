export type Company = {code:string; name:string; years:number[]}
export type Report = {id:string; code:string; name:string; year:number; title:string; pages:number}
export type Fact = Report & {page:number; section:string; claim:string; quote:string}
export type Answer = {facts:Fact[]; message:string; pipeline?:Pipeline}

// 流式回答（POST /api/ask/stream）的 SSE 事件载荷；事件序 stage→citations→delta→done，
// 失败以 error 事件终态。message 为客服话术/证据不足等非流式路径的展示文案。
export type StageEvent = {stage:string; ms?:number; skipped?:boolean}
export type DoneEvent = {ms:number; usage:{total:number; output:number}|null; message:string;
  replaced?:boolean; pipeline?:Pipeline}
export type ErrorEvent = {message:string; pipeline?:Pipeline}

// 问答全过程（debug=true 时 /ask 响应携带）。字段与 src/rag/pipeline_trace.py 一致；
// 503 部分过程下阶段可能只有 ms，故各字段均可缺省。
export type Scores = {bm25:number|null; dense:number|null; rrf:number}
export type Recalled = {key:string; report_id:number; name:string; code:string; year:number; page:number; section:string; scores:Scores; text:string}
export type Reranked = {key:string; rerank_score:number|null; rank_fusion:number; rank_rerank:number}
export type ContextBlock = {key:string; report_id:number; page:number; section:string; text:string; code:string; name:string; year:number; title:string; pages:number}
export type DroppedBlock = {key:string; report_id:number; page:number; section:string; text:string; code:string; name:string; year:number; title:string; pages:number; reason:string}
export type Verified = {key:string|null; quote_ok:boolean; page_ok:boolean|null; shown:boolean}
export type RoutingStage = {route?:string; kind?:string; matched?:string; floor?:{top_score:number|null; threshold:number; triggered:boolean}; ms?:number}
export type ScopeStage = {companies?:string[]; years?:number[]; basis?:{params:boolean; names:string[]; codes:string[]; years:number[]; ranges:[string,string][]}; error?:string; ms?:number}
export type DecomposeStage = {sub_queries?:string[]; fallback?:boolean; error?:string|null; model?:string; cached?:boolean; usage?:{total:number; output:number}|null; ms?:number}
export type EmbedStage = {model?:string; cached?:boolean; ms?:number}
export type RecallStage = {candidates?:Recalled[]; total?:number; runs?:number; ms?:number}
export type RerankStage = {enabled?:boolean; model?:string; cached?:boolean; candidates?:Reranked[]; ms?:number}
export type ContextStage = {blocks?:ContextBlock[]; dropped?:DroppedBlock[]; tokens_estimate?:number; ms?:number}
export type PromptStage = {system?:string; user?:string; ms?:number}
export type GenerateStage = {model?:string; cached?:boolean; raw?:string|null; facts?:unknown; usage?:{total:number; output:number}|null; leak?:{hit:string}; ms?:number}
export type VerifyStage = {facts?:Verified[]; ms?:number}
export type SynthesisStage = {model?:string; cached?:boolean; raw?:string|null; usage?:{total:number; output:number}|null; leak?:{hit:string}; ms?:number}
export type Pipeline = {version:number; stages:{
  routing?:RoutingStage
  scope?:ScopeStage
  decompose?:DecomposeStage
  embed?:EmbedStage
  recall?:RecallStage
  rerank?:RerankStage
  context?:ContextStage
  prompt?:PromptStage
  generate?:GenerateStage
  verify?:VerifyStage
  synthesis?:SynthesisStage
}}

// 503 等失败响应可携带部分 pipeline，错误态也能渲染全过程面板。
export class ApiError extends Error {
  pipeline?: Pipeline
  constructor(message:string, pipeline?:Pipeline){ super(message); this.pipeline = pipeline }
}

export type Entry = Report & {blocks:number; vectors:number; indexed:number; enabled:boolean; citations:number[]}
export type Dashboard = {
  reports:Entry[]
  models:Record<string,number>
  config:{index:string; ocr:string; embedding:string; dim:number; rerank:string; chat:string; engine:string}
  usage:{model:string;task:string;input:number;output:number;count:number;cost:number}[]
}

export async function request<T>(path:string, method='GET', data?:unknown):Promise<T> {
  let r:Response
  try {
    const isForm = data instanceof FormData
    r = await fetch('/api/'+path, {method,cache:'no-store',
      headers:isForm ? undefined : {'content-type':'application/json'},
      body: data===undefined ? undefined : isForm ? data : JSON.stringify(data)})
  } catch {
    throw new Error('连接失败，请检查本地服务后重试。')
  }
  if (r.status === 401 && path !== 'session') window.location.replace('/admin/login')
  const result = await r.json().catch(()=>null)
  if (!r.ok || !result) throw new ApiError(result?.detail || result?.message || '请求未完成，请稍后重试。', result?.pipeline)
  return result
}

// 解析进度面板数据（GET /admin/ingest-status，30 秒自动刷新）。
export type IngestReport = {rid:string; code:string; year:number; title:string; status:string;
  pages_est:number; parts:number; submitted:number; published:number; failed:number;
  pages_done:number; chunks:number; progress:number}
export type IngestStatus = {reports:IngestReport[];
  queue:{submitted:number; parsing:number; done:number; failed:number; deferred:number};
  service:{updated_at:string; running:boolean}}
// 切片明细（GET /admin/reports/{rid}/chunks）。
export type ChunkSummary = {total_chunks:number; total_chars:number; avg_chars:number;
  max_chars:number; min_chars:number; pages_covered:number;
  chunks:{id:string; page:number; section:string; chars:number; preview:string}[]}
export type ChunkBody = {id:string; report_id:string; page:number; section:string; body:string}
