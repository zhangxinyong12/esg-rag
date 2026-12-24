"""内网 RAG 服务。文件、数据库凭据和百炼密钥只在服务端处理。"""
import asyncio
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import closing, contextmanager

import pypdfium2 as pdf
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import admin, bailian, decompose, metrics_query, routing, search, tracing
from .corpus import ROOT, source_path
from .database import connect, INDEX
from .index import digest

from .pipeline_trace import PipelineTrace
from .search import EMPTY, Search, grounded, scope

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
pdf_lock = threading.Lock()  # PDFium 的同进程调用需要串行。
slots = threading.BoundedSemaphore(4)
logger = logging.getLogger("uvicorn.error")


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return JSONResponse({"detail": "请检查输入内容和筛选条件。"}, status_code=422)


@app.middleware("http")
async def boundary(request, call_next):
    try:
        result = await call_next(request)
    except Exception as exc:
        logger.error("request failed method=%s error=%s", request.method, type(exc).__name__)
        return JSONResponse({"detail": "服务暂不可用，请检查数据库和应用状态。"}, status_code=503)
    result.headers["Cache-Control"] = "private, no-store"
    result.headers["X-Content-Type-Options"] = "nosniff"
    return result


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Question(Input):
    question: str = Field(min_length=1, max_length=500)
    companies: list[str] = Field(default_factory=list, max_length=20)
    years: list[int] = Field(default_factory=list, max_length=4)
    # debug 只增不改：true 时响应多带 pipeline 全过程对象，检索与生成不受影响。
    debug: bool = False


class Login(Input):
    # password 为 ADMIN_PASSWORD 固定密码（页面唯一入口）；code 为应急一次性码（兼容保留）。
    # 两字段均可缺省；全部无效时由 /session 统一返回 401，不区分错因。
    code: str = Field(default="", max_length=128)
    password: str = Field(default="", max_length=128)


class Change(Input):
    enabled: bool
    name: str | None = None   # metadata 编辑（v1：标题与公司名可改，代码/年度建后锁死）
    title: str | None = None


def authorized(request: Request):
    with connect() as db:
        if not admin.valid(db, request.cookies.get(admin.COOKIE)):
            raise HTTPException(401, "管理员会话无效或已过期。")
        yield db


@app.get("/health")
def health():
    with connect() as db:
        db.execute("SELECT id FROM reports LIMIT 1")
        if INDEX in ("mineru", "family"):
            ready = db.execute("""SELECT (SELECT count(*) FROM reports)=80 AND
              NOT EXISTS(SELECT 1 FROM chunks c WHERE NOT EXISTS
                (SELECT 1 FROM rag.embeddings e WHERE e.model=%s AND e.fingerprint=c.fingerprint))""",
                (bailian.DEFAULT,)).fetchone()[0]
            if not ready:
                raise HTTPException(503, "新版报告或向量尚未齐备。")
    return {"ok": True}


@app.post("/session")
def login(body: Login, response: Response):
    # 固定密码（ADMIN_PASSWORD）为主通道，一次性码保留为应急手段，两者签发同一 8 小时会话；
    # 应急码可粘贴进页面同一个密码框（密码路径未命中时转一次性码路径）。
    # 任何失败——密码错、码无效、环境未配置、凭据为空——统一返回同一错误，不向调用方区分。
    fixed = os.environ.get("ADMIN_PASSWORD") or ""
    credential = body.password or body.code
    token = None
    if fixed and credential and secrets.compare_digest(credential.encode("utf-8"), fixed.encode("utf-8")):
        with connect() as db, db.transaction():
            token = admin.grant(db)
    if token is None and credential:
        with connect() as db:
            token = admin.exchange(db, credential)
    if not token:
        raise HTTPException(401, "登录凭据有误或已过期，请重试。")
    response.set_cookie(admin.COOKIE, token, max_age=28800, httponly=True, samesite="strict")
    return {"ok": True}


@app.delete("/session")
def logout(request: Request, response: Response, db=Depends(authorized)):
    db.execute("DELETE FROM rag.admin_tokens WHERE digest=%s", (digest(request.cookies[admin.COOKIE]),))
    response.delete_cookie(admin.COOKIE)
    return {"ok": True}


@app.get("/catalog")
def catalog():
    with connect() as db:
        rows = db.execute("""SELECT code,name,array_agg(year ORDER BY year) FROM reports
                             WHERE enabled GROUP BY code,name ORDER BY code""")
        return {"companies": [dict(code=c, name=n, years=ys) for c, n, ys in rows]}


@contextmanager
def capacity():
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "当前查询较多，请稍后重试。")
    try:
        yield
    finally:
        slots.release()


def respond(trace, facts, message, *, debug=False):
    # debug=false 时响应结构与现状完全一致：不出现 pipeline 键。
    body = {"facts": facts, "message": message}
    if debug:
        body["pipeline"] = trace.to_dict()
    return body


def run_pipeline(q, companies, years, on_stage=None):
    """共享问答管线（/ask 与 /api/ask/stream 同源）。on_stage 为可选进度回调，
    在各阶段完成时收到 {"stage": 名称, "ms": 耗时}（分解关闭时 {"skipped": True}）；
    /ask 不传回调、行为与原实现完全一致。返回终态 dict：outcome（状态/结果）、
    trace（全过程埋点）与总耗时 ms。"""
    started = time.perf_counter()
    trace = PipelineTrace()  # 埋点全程收集各阶段数据；仅 debug 时进入响应。
    outcome = {"status": "error", "scope": ([], []), "facts": [], "message": ""}

    def stage(name, **extra):
        if on_stage:
            data = {"stage": name}
            ms = (trace.stages.get(name) or {}).get("ms")
            if ms is not None:
                data["ms"] = ms
            data.update(extra)
            on_stage(data)

    try:
        # 第⓪步意图路由：meta/闲聊命中即返回客服话术，完全跳过 ①-⑧。
        with trace.stage("routing"):
            route = routing.classify(q)
            if route:
                trace.set("routing", route="safe_reply", kind=route.kind,
                          matched=route.matched)
                outcome.update(status="routed_meta", message=route.reply)
                stage("routing")
                return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
            trace.set("routing", route="pass")
        stage("routing")
        filters = codes, years = scope(q, companies, years, trace=trace)
    except ValueError as exc:
        outcome.update(status="scope_error", message=str(exc))
        stage("scope")
        return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
    outcome["scope"] = (sorted(codes), sorted(years))
    stage("scope")
    if len(codes or [None])*len(years or [None]) > 6:
        # 纯校验拒绝，任何步骤未执行：与现状一致，不带 pipeline。
        outcome.update(status="too_many_combos",
                       message="请缩小范围，每次最多比较 6 个公司与年度组合。")
        return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
    try:
        with capacity():
            search = Search()
            with closing(search.db):
                ready = {(c, y) for (c, y), r in search.reports.items() if r["enabled"]
                         and (not codes or c in codes) and (not years or y in years)}
                if not ready:
                    outcome.update(status="no_reports",
                                   message="所选范围暂无已启用的报告，请调整公司或报告年度。")
                    return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                try:
                    # 结构化指标直答：指标类问题先查 metrics 表，零 LLM 调用。
                    # 全命中→直接返回；部分命中→直答 facts + 未命中指标构造子查询走 RAG 补齐；
                    # 全未命中→纯 RAG 照旧。直答 facts 始终前置合并。
                    direct = metrics_query.query_metrics(q, codes, years, search.db)
                    trace.set("metrics_lookup", status=direct["status"],
                              matched=direct["matched"], missing=direct["missing"])
                    stage("metrics_lookup")
                    direct_facts = direct["facts"]
                    if direct["status"] == "all":
                        outcome.update(status="direct_answer", facts=direct_facts, message="")
                        return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                    partial = direct["status"] == "partial"
                    texts = [q]
                    if partial:
                        # 未命中指标构造子查询，RAG 专注补齐缺失指标。
                        texts = list(direct["missing"])
                    # 查询分解：仅纯 RAG 路径走原问题分解；混合路径子查询已定向。
                    if not partial:
                        if decompose.enabled():
                            with trace.stage("decompose"):
                                subs, error = decompose.plan(q)
                                usage = bailian.usage_record()
                                if subs and len(subs) > 1:
                                    texts = subs
                                trace.set("decompose", sub_queries=texts, fallback=subs is None,
                                          error=error, model=bailian.CHAT,
                                          cached=subs is not None and usage is None, usage=usage)
                            stage("decompose")
                        else:
                            stage("decompose", skipped=True)
                    vectors = search.prepare(bailian.DEFAULT, texts, trace=trace)
                    # 单问题走原始单路路径（queries=None）；多路按子问题逐路召回。
                    queries = list(zip(texts, vectors)) if len(texts) > 1 else None
                    floor = routing.score_floor()
                    # Web 检索恒经重排（Question 已无 rerank 参数）；CLI/评测经 --rerank 自行控制。
                    # recall/rerank 的流式进度由 rank 的 progress 挂钩按真实完成时机上报。
                    hits = search.rank(q, filters, None if queries else vectors[0],
                                       rerank=True, k=8, trace=trace, floor=floor,
                                       queries=queries, progress=lambda name: stage(name))
                    if routing.off_scope(hits, floor):
                        # 召回后分数门槛判超范围：跳过重排与生成，返回客服话术。
                        outcome.update(status="off_scope", message=routing.REPLY_OFF_SCOPE)
                        return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                    if not hits and not direct_facts:
                        outcome.update(status="empty_recall", message=EMPTY)
                        return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                    facts, missing = grounded(q, hits, search, filters, trace=trace,
                                              sub_queries=texts if len(texts) > 1 else None,
                                              progress=lambda name: stage(name))
                except bailian.ServiceError as exc:
                    logger.warning("upstream unavailable: %s", exc)
                    outcome.update(status="upstream_error",
                                   message="模型服务或向量索引暂不可用，请联系管理员检查配置。")
                    return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                # grounded 只返回已过逐字校验的 facts，条数与 result 一致；
                # 输出过滤先于引用入库，被拦回答不计入引用统计。
                if not facts and direct_facts:
                    # 混合路径下 RAG 未产出：仅返回直答 facts，message 留空。
                    outcome.update(status="direct_answer", facts=direct_facts, message="")
                    return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                message = " ".join(missing) if facts else EMPTY
                leak = routing.prompt_leak([claim for _, claim, _ in facts] + [message])
                if leak:
                    # 生成后输出过滤（L2 防泄露）：整条响应替换为安全话术，⑦ 如实标记。
                    trace.set("generate", leak={"hit": leak})
                    outcome.update(status="leak_filtered", message=routing.REPLY_LEAK)
                    return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
                result = []
                with search.db.transaction():
                    for c, claim, quote in facts:
                        r = search.reports[c.code, c.year]
                        search.db.execute("""INSERT INTO citations(report_id,page) VALUES (%s,%s)
                            ON CONFLICT(report_id,page) DO UPDATE SET cited_at=now()""", (r["id"], c.page))
                        result.append(dict(id=r["id"], code=c.code, name=c.name, year=c.year,
                                           title=r["title"], pages=r["pages"], page=c.page,
                                           section=search.heading(c, quote), claim=claim, quote=quote))
                if direct_facts:
                    # 混合响应：结构化直答 facts 前置，RAG facts 后置。
                    result = [*direct_facts, *result]
                outcome.update(status="ok" if result else "no_facts", facts=result, message=message)
                return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
    except HTTPException as exc:
        if exc.status_code == 429:  # 并发上限：单独标记，便于区分负载与故障。
            outcome.update(status="busy", message=str(exc.detail))
            return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}
        raise
    return {"outcome": outcome, "trace": trace, "ms": _elapsed(started)}


def _elapsed(started):
    return round((time.perf_counter() - started) * 1000, 1)


@app.post("/ask")
def ask(body: Question):
    started = time.perf_counter()
    r = None
    try:
        r = run_pipeline(body.question, body.companies, body.years)
        outcome, trace = r["outcome"], r["trace"]
        if outcome["status"] == "too_many_combos":
            raise HTTPException(422, outcome["message"])
        if outcome["status"] == "upstream_error":
            if body.debug:
                # 上游故障：已完成阶段的部分过程随 503 返回。
                return JSONResponse(status_code=503, content={
                    "message": outcome["message"], "pipeline": trace.to_dict()})
            # debug=false 响应与现状完全一致：保持 {"detail": …}，无 pipeline。
            raise HTTPException(503, outcome["message"]) from None
        if outcome["status"] == "busy":
            raise HTTPException(429, outcome["message"])
        return respond(trace, outcome["facts"], outcome["message"], debug=body.debug)
    finally:
        outcome = r["outcome"] if r else {"status": "error", "scope": ([], []),
                                          "facts": [], "message": ""}
        tracing.record(question=body.question, pipeline=r["trace"] if r else None,
                       index=INDEX, status=outcome["status"], scope=outcome["scope"],
                       facts=outcome["facts"], message=outcome["message"],
                       duration_ms=round((time.perf_counter() - started) * 1000, 1))


class _Aborted(Exception):
    """客户端已断开：worker 内部中止信号，绝不外泄为错误响应。"""


class _LeakCut(Exception):
    """流式合成命中提示词指纹：立即切断，指纹随异常上抛供埋点记录。"""

    def __init__(self, fingerprint):
        super().__init__(fingerprint)
        self.fingerprint = fingerprint


# 流式端点的错误态：与 /ask 的 HTTP 状态码口径一致，但以 error 事件送达。
_STREAM_ERROR_STATUSES = ("too_many_combos", "busy", "upstream_error")


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _synthesize(q, facts, trace, publish, cancelled):
    """阶段二合成：把已通过逐字+原页复核的编号 facts 交给 qwen-flash 流式改写为
    连贯中文回答。delta 经缓冲滞后指纹扫描（LeakScanner）后才发布，命中即切断。
    返回 dict(text=已放行全文, usage=用量摘要, leak=命中指纹或 None)。"""
    numbered = [{"编号": i, "内容": f["claim"],
                 "来源": f"{f['name']}（{f['code']}）{f['year']}年 第{f['page']}页"}
                for i, f in enumerate(facts, 1)]
    messages = [{"role": "system", "content": search.SYNTHESIS_PROMPT},
                {"role": "user", "content": json.dumps({"问题": q, "事实": numbered},
                                                       ensure_ascii=False)}]
    scanner = routing.LeakScanner()
    state = {"text": "", "usage": None, "leak": None, "cached": False}

    def on_delta(chunk):
        if cancelled.is_set():
            raise _Aborted()
        state["text"] += chunk  # 上游原文（埋点用，含未放行部分）
        safe, hit = scanner.feed(chunk)
        if hit:
            raise _LeakCut(hit)
        if safe:
            publish(("delta", {"text": safe}))

    with trace.stage("synthesis"):
        try:
            _text, usage, cached = bailian.generate_stream(messages, on_delta)
            state["usage"], state["cached"] = usage, cached
            if cached:
                # 缓存命中：完整文本一次性回放（整段扫描，命中同样切断）
                state["text"] += _text
                safe, hit = scanner.scan(_text)
            else:
                safe, hit = scanner.flush()
            if hit:
                raise _LeakCut(hit)
            if safe:
                publish(("delta", {"text": safe}))
        except _LeakCut as cut:
            state["leak"] = cut.fingerprint
    fields = dict(model=bailian.CHAT, cached=state["cached"], usage=state["usage"],
                  raw=state["text"])
    if state["leak"]:
        fields["leak"] = {"hit": state["leak"]}
    trace.set("synthesis", **fields)
    return state


def _stream_worker(body, publish, cancelled):
    """SSE 事件生产者：跑在后台线程，把管线进度与阶段二增量推给响应生成器。
    客户端断开（cancelled 置位）即中止上游，后台静默收尾、不再发送。"""
    started = time.perf_counter()
    result, status = None, "error"
    try:
        def on_stage(data):
            if cancelled.is_set():
                raise _Aborted()
            publish(("stage", data))

        result = run_pipeline(body.question, body.companies, body.years, on_stage=on_stage)
        outcome, trace = result["outcome"], result["trace"]
        status = outcome["status"]
        if status in _STREAM_ERROR_STATUSES:
            publish(("error", {"message": outcome["message"]}))
            return
        done = {"ms": _elapsed(started), "usage": None, "message": outcome["message"]}
        if status == "ok" and outcome["facts"]:
            publish(("citations", {"facts": outcome["facts"]}))
            synthesized = _synthesize(body.question, outcome["facts"], trace,
                                      publish, cancelled)
            if synthesized["leak"]:
                # 流式泄露防护（L2）：切断后改发安全话术，整条回答按被拦处理。
                outcome.update(status="leak_filtered", message=routing.REPLY_LEAK)
                status = "leak_filtered"
                done.update(message=routing.REPLY_LEAK, replaced=True)
            elif not synthesized["text"]:
                done["message"] = EMPTY  # 合成为空视同证据不足
            else:
                done["usage"] = synthesized["usage"]
            if body.debug:
                done["pipeline"] = trace.to_dict()
            publish(("done", done))
            return
        if body.debug:
            done["pipeline"] = trace.to_dict()
        publish(("done", done))
    except _Aborted:
        status = "cancelled"  # 客户端断开：中止上游并静默收尾，只如实上报埋点。
    except Exception as exc:
        logger.error("stream request failed error=%s", type(exc).__name__)
        publish(("error", {"message": "服务暂不可用，请检查数据库和应用状态。"}))
        status = "error"
    finally:
        publish(("end", None))
        duration = round((time.perf_counter() - started) * 1000, 1)
        if result is not None:
            outcome = result["outcome"]
            tracing.record(question=body.question, pipeline=result["trace"], index=INDEX,
                           status=status, scope=outcome["scope"], facts=outcome["facts"],
                           message=outcome["message"], duration_ms=duration)
        else:
            tracing.record(question=body.question, pipeline=None, index=INDEX, status=status,
                           scope=([], []), facts=[], message="", duration_ms=duration)


@app.post("/ask/stream")
async def ask_stream(body: Question, request: Request):
    """SSE 流式问答（两阶段：先按 /ask 同源管线校验 facts，再流式合成回答）。
    事件：stage（阶段完成）→ citations（校验通过的引用）→ delta（文本增量）→
    done（耗时+用量；replaced 表示流式泄露拦截后改发安全话术）；失败发 error。"""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    cancelled = threading.Event()

    def publish(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    # worker 在端点内即时启动：即便响应未来得及建立，管线也会完整收尾并上报埋点。
    threading.Thread(target=_stream_worker, args=(body, publish, cancelled),
                     name="ask-stream", daemon=True).start()

    async def events():
        try:
            while True:
                try:
                    if await request.is_disconnected():
                        cancelled.set()
                        return
                except Exception:  # 断连探测失败不阻断回答流
                    pass
                try:
                    kind, data = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                if kind == "end":
                    return
                yield _sse(kind, data)
        finally:
            cancelled.set()  # 任何退出路径都中止上游，后台不再发送

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


@app.get("/admin")
def dashboard(db=Depends(authorized)):
    rows = db.execute("""WITH totals AS (
        SELECT report_id, count(*) AS blocks, count(DISTINCT page) AS indexed, count(e.model) AS vectors
        FROM chunks c LEFT JOIN rag.embeddings e ON e.fingerprint=c.fingerprint AND e.model=%s
        GROUP BY report_id)
        SELECT r.id,r.code,r.name,r.year,r.title,r.pages,r.enabled,t.blocks,t.indexed,t.vectors,
        ARRAY(SELECT page FROM citations x WHERE x.report_id=r.id ORDER BY page)
        FROM reports r LEFT JOIN totals t ON r.id=t.report_id ORDER BY r.year DESC,r.code""",
        (bailian.DEFAULT,))
    keys = "id code name year title pages enabled blocks indexed vectors citations".split()
    reports = [dict(zip(keys, row)) for row in rows]
    models = dict(db.execute("""SELECT model,count(*) FROM rag.embeddings e WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.fingerprint=e.fingerprint) GROUP BY model"""))
    return dict(reports=reports, models=models, usage=bailian.usage(db),
                config=dict(index=INDEX, ocr=bailian.OCR, embedding=bailian.DEFAULT, dim=bailian.DIM, rerank=bailian.RERANK,
                            chat=bailian.CHAT, engine=db.execute(
                                "SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0]))


@app.get("/admin/ingest-status")
def ingest_status(db=Depends(authorized)):
    """年报解析进度面板数据：管线落盘快照（报告状态/队列/心跳）+ annual 库实时计数。
    快照由常驻管线每轮（5 分钟间隔）原子写入 data/raw/annual/ingest-status.json。"""
    path = ROOT / "data/raw/annual/ingest-status.json"
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(503, "解析管线尚未产出进度快照，请确认 esg-annual-ingest 服务在运行。")
    counts = {r[0]: (r[1], r[2]) for r in db.execute(
        """SELECT report_id, count(DISTINCT page), count(*) FROM chunks GROUP BY report_id""").fetchall()}
    reports = []
    for r in snap.get("reports", []):
        pages_done, chunks = counts.get(r["rid"], (0, 0))
        est = r.get("pages_est") or 0
        reports.append(dict(r, pages_done=pages_done, chunks=chunks,
                            progress=round(min(pages_done / est, 1), 3) if est else 0))
    # 心跳 15 分钟内视为运行中（轮询间隔 5 分钟，容忍单轮收集耗时）。
    running = time.time() - snap.get("heartbeat", 0) < 900
    return dict(reports=reports, queue=snap.get("queue", {}),
                service=dict(updated_at=snap.get("updated_at"), running=running))


@app.get("/admin/reports/{rid}/chunks")
def report_chunks(rid: str, db=Depends(authorized)):
    """切片明细（管理后台）：汇总（总数/字符分布/覆盖页数）+切片列表（preview 前 120 字）。"""
    table = "rag" if INDEX == "baseline" else INDEX
    rows = db.execute(f"""SELECT id, page, section, body FROM {table}.chunks
        WHERE report_id=%s ORDER BY page, id""", (rid,)).fetchall()
    if not rows:
        raise HTTPException(404, "该报告暂无切片（可能仍在解析中）。")
    sizes = [len(r[3]) for r in rows]
    return dict(
        total_chunks=len(rows), total_chars=sum(sizes),
        avg_chars=round(sum(sizes) / len(sizes), 1),
        max_chars=max(sizes), min_chars=min(sizes),
        pages_covered=len({r[1] for r in rows}),
        chunks=[dict(id=r[0], page=r[1], section=r[2], chars=len(r[3]),
                     preview=r[3][:120]) for r in rows])


@app.get("/admin/reports/{rid}/chunks/{chunk_id}")
def chunk_body(rid: str, chunk_id: int, db=Depends(authorized)):
    """单切片全文（管理后台切片表行展开）。"""
    table = "rag" if INDEX == "baseline" else INDEX
    row = db.execute(f"""SELECT id, report_id, page, section, body FROM {table}.chunks
        WHERE id=%s AND report_id=%s""", (chunk_id, rid)).fetchone()
    if not row:
        raise HTTPException(404, "切片不存在或不在该报告内。")
    return dict(id=row[0], report_id=row[1], page=row[2], section=row[3], body=row[4])


@app.post("/admin/reports")
def upload_report(file: UploadFile, code: str = Form(...), name: str = Form(...),
                  year: int = Form(...), title: str = Form(...), db=Depends(authorized)):
    """手动上传年报 PDF：存 data/raw/annual/manual/ 并登记 registry，常驻管线自动解析。
    校验：PDF 头字节、大小 ≤100MB、必填字段、代码 6 位与年度范围；幂等按 (code, year)。"""
    if not re.fullmatch(r"\d{6}", code or ""):
        raise HTTPException(422, "公司代码须为 6 位数字。")
    if not 2020 <= year <= 2030:
        raise HTTPException(422, "年度须在 2020-2030 之间。")
    for label, value in (("公司名", name), ("标题", title)):
        if not (value or "").strip():
            raise HTTPException(422, label + "不能为空。")
    if (file.content_type or "") not in ("application/pdf", "application/octet-stream"):
        raise HTTPException(415, "仅接受 PDF 文件。")
    head = file.file.read(5)
    if not head.startswith(b"%PDF"):
        raise HTTPException(415, "文件头不符合 PDF 格式。")
    rest = file.file.read()
    if len(rest) > 100 * 1024 * 1024:
        raise HTTPException(413, "文件超过 100MB 上限。")
    content = head + rest
    sha = hashlib.sha256(content).hexdigest()
    manual = ROOT / "data/raw/annual/manual"
    manual.mkdir(parents=True, exist_ok=True)
    dest = manual / f"{code}-{year}-manual.pdf"
    dest.write_bytes(content)
    import pypdfium2 as _pdf
    try:
        pages = len(_pdf.PdfDocument(str(dest)))
    except Exception:
        dest.unlink()
        raise HTTPException(422, "PDF 无法解析，请确认文件完整。") from None
    rid = f"{code}{year}"
    with db.transaction():
        existing = db.execute("SELECT id FROM reports WHERE id=%s", (rid,)).fetchone()
        if existing:
            raise HTTPException(409, "该公司该年度的报告已存在，可先删除再上传。")
        db.execute("""INSERT INTO reports(id,code,name,year,disclosed,title,url,path,sha256,pages)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (rid, code, name, year, year + 1, title, "", f"data/raw/annual/manual/{dest.name}",
             sha, pages))
    reg_path = ROOT / "data/raw/annual/annual-registry.json"
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        reg = {}
    reg[f"{code.lstrip('0') or code}-{year}"] = dict(
        code=code.lstrip("0") or code, name=name, year=year, title=title,
        file=f"manual/{dest.name}", sha256=sha, bytes=len(content),
        pages=pages, disclosed=year + 1, source="manual")
    tmp = reg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(reg_path)
    return dict(id=rid, pages=pages, status="待解析")


class DeleteBody(Input):
    confirm: str


@app.delete("/admin/reports/{rid}")
def delete_report(rid: str, body: DeleteBody, db=Depends(authorized)):
    """删除报告：级联清理 DB（reports 级联 pages/chunks/artifacts/citations，metrics 手工删）、
    registry 标 deleted、PDF 移入 data/raw/trash（30 天后再物理清理）。
    解析中禁删：进度快照状态为解析中时返回 409。"""
    row = db.execute("SELECT code, name, path FROM reports WHERE id=%s", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "报告不存在。")
    code, name, rel_path = row[0], row[1], row[2]
    snap = ROOT / "data/raw/annual/ingest-status.json"
    if snap.is_file():
        try:
            stat = {r["rid"]: r["status"] for r in json.loads(snap.read_text(encoding="utf-8"))
                    .get("reports", [])}
            if stat.get(rid) == "解析中":
                raise HTTPException(409, "该报告解析中，请等待完成后再删除。")
        except ValueError:
            pass
    if body.confirm != name:
        raise HTTPException(422, "请输入公司名确认删除操作。")
    with db.transaction():
        db.execute("DELETE FROM metrics WHERE company_code=%s AND metric_year=%s",
                   (code, int(rid[-4:])))
        db.execute("DELETE FROM reports WHERE id=%s", (rid,))  # 级联 pages/chunks/artifacts
    pdf = ROOT / rel_path if rel_path.startswith("data/") else ROOT / "data" / rel_path
    if pdf.is_file():
        trash = ROOT / "data/raw/trash"
        trash.mkdir(parents=True, exist_ok=True)
        pdf.replace(trash / (rid + "-" + pdf.name))
    reg_path = ROOT / "data/raw/annual/annual-registry.json"
    if reg_path.is_file():
        try:
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
            year = rid[-4:]
            key = next((k for k in reg if k.endswith("-" + year)
                        and reg[k].get("code", "").ljust(6, "0") == code), None)
            if key:
                reg[key]["deleted"] = True
                tmp = reg_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(reg_path)
        except (OSError, ValueError):
            pass
    return dict(deleted=rid)


@app.patch("/admin/{rid}")
def update(rid: str, change: Change, db=Depends(authorized)):
    with db.transaction():
        table = "rag" if INDEX == "baseline" else INDEX
        sets = ["enabled=%s"]
        params: list = [change.enabled]
        if change.name is not None and change.name.strip():
            sets.append("name=%s")
            params.append(change.name.strip())
        if change.title is not None and change.title.strip():
            sets.append("title=%s")
            params.append(change.title.strip())
        params.append(rid)
        row = db.execute(f"UPDATE {table}.reports SET {','.join(sets)} WHERE id=%s "
                         "RETURNING enabled,name,title", tuple(params)).fetchone()
        if not row:
            raise HTTPException(404, "没有这份报告。")
        # 报告状态跟随公告 ID，即使在切换索引后也不能悄悄重新启用。
        other = "rag" if table == "mineru" else "mineru"
        db.execute(f"UPDATE {other}.reports SET enabled=%s WHERE id=%s", (change.enabled, rid))
    return {"enabled": row[0], "name": row[1], "title": row[2]}


def original(request, rid, page):
    with connect() as db:
        row = db.execute("SELECT path,sha256,pages,enabled FROM reports WHERE id=%s", (rid,)).fetchone()
        if (not row or not 1 <= page <= row[2]
                or not (row[3] or admin.valid(db, request.cookies.get(admin.COOKIE)))):
            raise HTTPException(404, "未找到报告或页码。")
    try:
        path = source_path({"path": row[0]})
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != row[1]:
                raise HTTPException(409, "PDF 与入库版本不一致，已停止预览。")
        return path
    except (ValueError, OSError):
        raise HTTPException(404, "报告原件不可用。") from None


@app.get("/reports/{rid}/pdf")
def full_pdf(request: Request, rid: str):
    return FileResponse(original(request, rid, 1), media_type="application/pdf",
                        headers={"Content-Disposition": "inline"})


@app.get("/reports/{rid}/pages/{page}")
def preview(request: Request, rid: str, page: int):
    path = original(request, rid, page)
    with pdf_lock, pdf.PdfDocument(path) as doc:
        p = doc[page-1]
        bitmap = p.render(scale=2300/max(p.get_size()))
        data = io.BytesIO()
        bitmap.to_pil().convert("RGB").save(data, "JPEG", quality=91)
        bitmap.close()
    return Response(data.getvalue(), media_type="image/jpeg")
