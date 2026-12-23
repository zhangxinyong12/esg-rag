"""/ask 线上问答的 Langfuse 埋点（可选）。独立于 langfuse_sync.py 的实验同步，复用其
裸 OTLP HTTP POST 模式（无 SDK 依赖），每次请求产生一条名为 ask 的 trace 与至多三条
子观测（嵌入/重排/生成）。Langfuse 成本引擎只认 GENERATION 类型观测上的结构化用量，
故子观测以 langfuse.observation.type=generation 上报，属性遵循 OTel GenAI 语义约定：
gen_ai.request.model 与 gen_ai.usage.input_tokens/output_tokens/total_tokens。
缓存命中（无本次用量）不发子观测：未消耗 token 就没有成本可算。

硬性隔离：响应生成后由后台线程发送，3 秒超时即弃；任何异常只记日志，绝不影响问答。
payload 控制键：input=问题与解析出的公司×年度 scope，output=facts 摘要（claim/公司/
年度/页码）与 message；metadata=索引名、状态、耗时、缓存命中、token 用量与候选数量。
不写候选正文、引文、prompt 与模型原始返回。
"""
import json
import logging
import os
import threading
import time
import uuid
from urllib.parse import urlparse

import requests

# 与 api.py 同一口径，容器日志（uvicorn）内可见。
logger = logging.getLogger("uvicorn.error")

DEFAULT_ENDPOINT = "http://127.0.0.1:3001/api/public/otel"
_TIMEOUT = 3  # 秒；超时即放弃本次上报
_OFF_VALUES = ("0", "false", "no", "off")  # 仅显式关闭生效；缺省/空/其他一律启用
_warned = False
_warn_lock = threading.Lock()


def _disable(message):
    global _warned
    with _warn_lock:
        if not _warned:
            _warned = True
            logger.warning("%s，线上问答埋点自动禁用", message)


def _config():
    """返回（是否启用, 完整上报 URL）。配置缺失或非法时禁用并告警一次。"""
    if os.environ.get("LANGFUSE_TRACING_ENABLED", "").strip().lower() in _OFF_VALUES:
        return False, None
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        _disable("LANGFUSE_PUBLIC_KEY/SECRET_KEY 任一缺失")
        return False, None
    endpoint = os.environ.get("LANGFUSE_OTLP_ENDPOINT", "").strip() or DEFAULT_ENDPOINT
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        _disable(f"LANGFUSE_OTLP_ENDPOINT 非法（{endpoint}）")
        return False, None
    return True, endpoint.rstrip("/") + "/v1/traces"


def _attr(value):
    """OTLP 属性统一为字符串：布尔转小写 JSON 口径，容器转 JSON 文本。"""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _metadata(pipeline, index, status, duration_ms, facts):
    stages = pipeline.stages if pipeline is not None else {}
    meta = {"index": index, "status": status, "duration_ms": duration_ms}
    for name, stage in stages.items():
        if "ms" in stage:
            meta[f"stage_{name}_ms"] = stage["ms"]
    for name in ("embed", "rerank", "generate", "synthesis"):
        stage = stages.get(name) or {}
        if "cached" in stage:
            meta[f"cached_{name}"] = stage["cached"]
        usage = stage.get("usage")
        if usage:
            meta[f"usage_{name}_total"] = usage.get("total")
            meta[f"usage_{name}_output"] = usage.get("output")
    meta["candidates_recall"] = (stages.get("recall") or {}).get("total")
    meta["candidates_rerank"] = len((stages.get("rerank") or {}).get("candidates") or [])
    meta["candidates_facts"] = len(facts)
    routing_stage = stages.get("routing") or {}
    if routing_stage.get("route"):
        meta["routing_route"] = routing_stage["route"]
    if routing_stage.get("floor"):
        meta["floor_triggered"] = bool(routing_stage["floor"].get("triggered"))
    decompose_stage = stages.get("decompose") or {}
    if decompose_stage.get("sub_queries"):
        meta["sub_queries"] = decompose_stage["sub_queries"]
    if decompose_stage.get("fallback"):
        meta["decompose_fallback"] = True
    if (stages.get("generate") or {}).get("leak") or (stages.get("synthesis") or {}).get("leak"):
        meta["leak_filtered"] = True
    return {k: v for k, v in meta.items() if v is not None}


def _attributes(question, pipeline, index, status, scope, facts, message, duration_ms):
    companies, years = scope or ([], [])
    summary = [{"claim": f.get("claim"), "company": f.get("name"),
                "year": f.get("year"), "page": f.get("page")}
               for f in facts if isinstance(f, dict)]
    attrs = {
        "langfuse.trace.name": "ask",
        "langfuse.observation.input": json.dumps(
            {"question": question, "companies": companies, "years": years}, ensure_ascii=False),
        "langfuse.observation.output": json.dumps(
            {"message": message, "facts": summary}, ensure_ascii=False)}
    meta = _metadata(pipeline, index, status, duration_ms, facts)
    attrs.update({f"langfuse.trace.metadata.{k}": _attr(v) for k, v in meta.items()})
    return attrs


# 子观测按流水线顺序上报；名称与阶段一一对应（synthesis 为流式问答的阶段二合成）。
_CHILDREN = (("embed", "嵌入"), ("rerank", "重排"), ("generate", "生成"), ("synthesis", "合成"))


def _child_span(trace_id, parent_id, name, stage, root_start):
    """成本子观测：GENERATION 类型 + 模型名 + 结构化用量，Langfuse 据此计算成本。
    用量来自阶段就近采集的 usage（total/output），输入=总-output；耗时段取该阶段
    时长、落在 trace 起点上（payload 无各阶段绝对起点，时长本身才是成本相关的量）。"""
    attrs = {"langfuse.observation.type": "generation",
             "gen_ai.request.model": stage["model"]}
    usage = stage.get("usage") or {}
    total, output = usage.get("total"), usage.get("output")
    if isinstance(total, (int, float)):
        output = output if isinstance(output, (int, float)) else 0
        attrs.update({"gen_ai.usage.input_tokens": _attr(total - output),
                      "gen_ai.usage.output_tokens": _attr(output),
                      "gen_ai.usage.total_tokens": _attr(total)})
    end = root_start + int((stage.get("ms") or 0) * 1e6)
    return {"traceId": trace_id, "spanId": uuid.uuid4().hex[:16], "parentSpanId": parent_id,
            "name": name, "kind": 1, "startTimeUnixNano": str(root_start),
            "endTimeUnixNano": str(end),
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()]}


def _send(url, payload):
    try:
        started = time.time_ns()
        attrs = _attributes(**payload)
        span = {"traceId": uuid.uuid4().hex, "spanId": uuid.uuid4().hex[:16], "name": "ask",
                "kind": 1, "startTimeUnixNano": str(started - int(payload["duration_ms"] * 1e6)),
                "endTimeUnixNano": str(started),
                "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()]}
        spans = [span]
        stages = payload["pipeline"].stages if payload["pipeline"] is not None else {}
        for stage_name, obs_name in _CHILDREN:
            stage = stages.get(stage_name) or {}
            if stage.get("model") and stage.get("usage"):
                spans.append(_child_span(span["traceId"], span["spanId"], obs_name, stage,
                                         int(span["startTimeUnixNano"])))
        session = requests.Session()
        session.trust_env = False  # 埋点不经系统代理，与本机 Langfuse 直连。
        session.auth = (os.environ.get("LANGFUSE_PUBLIC_KEY") or "",
                        os.environ.get("LANGFUSE_SECRET_KEY") or "")
        response = session.post(url, json={"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]},
                                timeout=_TIMEOUT, allow_redirects=False,
                                headers={"x-langfuse-ingestion-version": "4"})
        if not 200 <= response.status_code < 300:
            logger.warning("langfuse 埋点被拒 HTTP %s", response.status_code)
    except Exception as exc:  # 埋点任何失败都只记日志，绝不影响问答。
        logger.warning("langfuse 埋点发送失败 %s", type(exc).__name__)


def record(question, pipeline=None, index="", status="ok", scope=(), facts=(),
           message="", duration_ms=0.0):
    """在响应后异步上报一条 trace；禁用时返回 None，否则返回发送线程（供测试等待）。"""
    enabled, url = _config()
    if not enabled:
        return None
    payload = {"question": question, "pipeline": pipeline, "index": index, "status": status,
               "scope": scope, "facts": facts, "message": message, "duration_ms": duration_ms}
    thread = threading.Thread(target=_send, args=(url, payload),
                              name="langfuse-trace", daemon=True)
    thread.start()
    return thread
