"""DashScope 北京地域。只记录用量，不记录请求、鉴权信息或错误响应体。"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
from dotenv import dotenv_values

from psycopg.types.json import Jsonb

from .corpus import ROOT
from .database import connect
from .index import digest

DEFAULT = "qwen3.7-text-embedding"
V4 = "text-embedding-v4"
MODELS = (DEFAULT, DEFAULT + "-flash", V4)
RERANK = "qwen3-rerank"
CHAT = "qwen-flash"
OCR = "qwen3.5-ocr"
BASE = "https://dashscope.aliyuncs.com"
DIM = 1024
_local = threading.local()


class ServiceError(RuntimeError):
    pass


def client():
    if not hasattr(_local, "session"):
        # Compose 按服务注入指定字段，解析作业与问答作业不共享凭据。
        config = os.environ if os.environ.get("ESG_DB_ROLE") else dotenv_values(
            ROOT / ".env", interpolate=False, encoding="utf-8-sig")
        key = config.get("DASHSCOPE_API_KEY") or config.get("BAILIAN_API_KEY")
        if not key:
            raise ServiceError("请在项目根目录 .env 配置 DASHSCOPE_API_KEY")
        session = requests.Session()
        session.trust_env = False
        session.headers["Authorization"] = "Bearer " + key
        _local.session = session
    return _local.session


def request(path, model, purpose, timeout=(10, 90), attempts=5, **params):
    _local.last_usage = None
    _local.last_response = None
    cache = None
    if purpose in ("rerank", "answer"):
        # 提示词、片段或模型变化时重新请求，鉴权头从不进入缓存或日志。
        payload = json.dumps([model, params], sort_keys=True, ensure_ascii=False)
        cache = digest(payload)
        with connect() as db:
            row = db.execute("SELECT payload FROM rag.model_cache WHERE fingerprint=%s", (cache,)).fetchone()
            if row:
                _local.last_response = row[0]
                return row[0]
    if os.getenv("ESG_OFFLINE") == "1":
        raise ServiceError(f"离线运行缺少 {model} 的响应缓存")
    for attempt in range(attempts):
        try:
            r = client().post(BASE + path, json={"model": model, **params},
                              allow_redirects=False, timeout=timeout)
        except requests.RequestException as exc:
            if attempt < 3 and purpose in ("ocr", "document"):
                time.sleep(2**attempt)
                continue
            raise ServiceError(f"{model} 连接失败 {type(exc).__name__}") from None
        if r.status_code == 200:
            break
        if r.status_code != 429 or attempt == attempts - 1:
            raise ServiceError(f"{model} HTTP {r.status_code}")
        time.sleep(5 * 2**attempt)
    try:
        data = r.json()
        usage = data["usage"]
        record = (model, purpose, usage["total_tokens"], usage.get("completion_tokens", 0))
    except (KeyError, ValueError, TypeError):
        raise ServiceError(f"{model} 返回格式异常") from None
    _local.last_usage = record
    with connect() as db, db.transaction():
        db.execute("INSERT INTO rag.usage_log(model,purpose,total,output) VALUES (%s,%s,%s,%s)", record)
        field = "choices" if purpose == "answer" else "output"
        if cache and field in data:
            db.execute("INSERT INTO rag.model_cache VALUES (%s,%s) ON CONFLICT DO NOTHING",
                       (cache, Jsonb({field: data[field]})))
    _local.last_response = data
    return data


def embed(model, kind, batch):
    data = request("/api/v1/services/embeddings/text-embedding/text-embedding",
                   model, kind, input={"texts": batch},
                   parameters={"text_type": kind, "dimension": DIM})
    try:
        # Flash 的原生接口返回 index，另两款返回 text_index。
        def position(row):
            return row.get("text_index", row.get("index"))

        rows = sorted(data["output"]["embeddings"], key=position)
        vectors = np.asarray([r["embedding"] for r in rows], dtype="<f4")
        if ([position(r) for r in rows] != list(range(len(batch)))
                or vectors.shape != (len(batch), DIM) or not np.isfinite(vectors).all()):
            raise ValueError
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not norms.all():
            raise ValueError
        return vectors / norms
    except (ValueError, KeyError, TypeError):
        raise ServiceError(f"{model} 向量维度、顺序或内容异常") from None


def vector_text(v):
    return "[" + ",".join(map(str, v.tolist())) + "]"


def queries(db, model, texts, cached_only=False):
    keys = [digest(t) for t in texts]
    found = dict(db.execute("""SELECT fingerprint, embedding::text FROM rag.query_embeddings
                            WHERE model=%s AND fingerprint=ANY(%s)""", (model, keys)))
    missing = {k: t for k, t in zip(keys, texts) if k not in found}
    if missing and cached_only:
        raise ServiceError(f"{model} 缺少 {len(missing)} 个缓存问题向量")
    size = 10 if model == V4 else 20
    for start in range(0, len(missing), size):
        batch = list(missing)[start:start+size]
        for k, v in zip(batch, embed(model, "query", [missing[key] for key in batch])):
            found[k] = vector_text(v)
            db.execute("""INSERT INTO rag.query_embeddings VALUES (%s,%s,%s::vector)
                          ON CONFLICT DO NOTHING""", (model, k, found[k]))
    return [found[k] for k in keys]


def embed_documents(db, model):
    # 只将缺失的文本送到百炼，已入库的向量只参与 SQL 运算。
    missing = db.execute("""SELECT DISTINCT ON (c.fingerprint)
        c.fingerprint, r.name || ' ' || r.year || '年 ' || c.section || chr(10) || c.body
        FROM chunks c JOIN reports r ON r.id=c.report_id
        LEFT JOIN rag.embeddings e ON e.model=%s AND e.fingerprint=c.fingerprint
        WHERE e.fingerprint IS NULL ORDER BY c.fingerprint""", (model,)).fetchall()
    size = 10 if model == V4 else 20

    def fetch(batch):
        return embed(model, "document", [text for key, text in batch])

    def save(batch, values):
        with db.transaction(), db.cursor() as cur:
            cur.executemany("""INSERT INTO rag.embeddings VALUES (%s,%s,%s::vector)
                               ON CONFLICT DO NOTHING""",
                            [(model, k, vector_text(v)) for (k, _), v in zip(batch, values)])

    batches = [missing[i:i+size] for i in range(0, len(missing), size)]
    if batches:
        save(batches[0], fetch(batches[0]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(1, len(batches), 4):
                group = batches[start:start+4]
                for batch, values in zip(group, pool.map(fetch, group)):
                    save(batch, values)
                print(model, min(start+4, len(batches)), "/", len(batches), flush=True)
    print(model, "新增向量", len(missing))


def last_usage():
    return getattr(_local, "last_usage", None)


def usage_record():
    """本次请求的用量摘要；None 即命中缓存或未发起调用。必须在对应调用后立即读取。"""
    usage = last_usage()
    return None if usage is None else {"total": usage[2], "output": usage[3]}


def last_response():
    # 全过程面板用：本次请求的原始响应（缓存命中时为缓存载荷）。只读，不进日志。
    return getattr(_local, "last_response", None)


def usage(db):
    rates = {DEFAULT: .5, MODELS[1]: .125, V4: .5, RERANK: .5, CHAT: .15, OCR: .5}
    rows = db.execute("""SELECT model, purpose, count(*), sum(total-output), sum(output)
                         FROM rag.usage_log GROUP BY model, purpose ORDER BY model, purpose""")
    return [dict(model=m, task=p, count=n, input=inp, output=out,
                 cost=(inp * rates[m] + out * (2 if m == OCR else 1.5))/1e6) for m, p, n, inp, out in rows]


def rerank(question, documents):
    data = request("/api/v1/services/rerank/text-rerank/text-rerank", RERANK, "rerank",
                   input={"query": question, "documents": documents},
                   parameters={"return_documents": False, "top_n": len(documents)})
    try:
        order = [r["index"] for r in data["output"]["results"]]
        if sorted(order) != list(range(len(documents))):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ServiceError("重排索引异常") from None
    return order


def generate(messages, timeout=(10, 90), attempts=5):
    data = request("/compatible-mode/v1/chat/completions", CHAT, "answer",
                   timeout=timeout, attempts=attempts,
                   messages=messages, enable_thinking=False, temperature=0,
                   response_format={"type": "json_object"}, max_tokens=1600)
    try:
        return json.loads(data["choices"][0]["message"]["content"])
    except (KeyError, IndexError, ValueError, TypeError):
        raise ServiceError("回答格式异常，未生成可验证的答案") from None


def generate_stream(messages, on_delta, timeout=(10, 120)):
    """阶段二流式合成回答（qwen-flash stream=true）。on_delta(text) 逐增量回调；
    回调抛出的任何异常都会关闭上游连接并原样上抛（客户端断开/泄露切断即中止）。
    合成结果指纹缓存（payload 存 {"text": …}）；缓存命中不发起回调，由调用方
    把完整文本一次性回放。返回 (完整文本, 用量摘要或 None, 是否缓存命中)。"""
    _local.last_usage = None
    params = {"messages": messages, "stream": True,
              "stream_options": {"include_usage": True},
              "enable_thinking": False, "temperature": 0, "max_tokens": 2000}
    payload = json.dumps([CHAT, params], sort_keys=True, ensure_ascii=False)
    cache = digest(payload)
    with connect() as db:
        row = db.execute("SELECT payload FROM rag.model_cache WHERE fingerprint=%s",
                         (cache,)).fetchone()
        if row:
            text = row[0]["text"]
            return text, None, True
    if os.getenv("ESG_OFFLINE") == "1":
        raise ServiceError(f"离线运行缺少 {CHAT} 的响应缓存")
    parts, usage = [], None
    for attempt in range(5):
        try:
            r = client().post(BASE + "/compatible-mode/v1/chat/completions",
                              json={"model": CHAT, **params}, allow_redirects=False,
                              timeout=timeout, stream=True)
        except requests.RequestException as exc:
            raise ServiceError(f"{CHAT} 连接失败 {type(exc).__name__}") from None
        if r.status_code == 200:
            break
        r.close()
        if r.status_code != 429 or attempt == 4:
            raise ServiceError(f"{CHAT} HTTP {r.status_code}")
        time.sleep(5 * 2**attempt)
    try:
        for line in r.iter_lines():
            if not line:
                continue
            if isinstance(line, bytes):
                line = line.decode("utf-8")
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            content, chunk_usage = None, None
            try:
                chunk = json.loads(data)
                choices = chunk.get("choices") or []
                if choices:
                    content = (choices[0].get("delta") or {}).get("content")
                chunk_usage = chunk.get("usage")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ServiceError(f"{CHAT} 返回格式异常") from None
            if content:
                parts.append(content)
                on_delta(content)
            if chunk_usage:
                usage = (CHAT, "synthesis", chunk_usage["total_tokens"],
                         chunk_usage.get("completion_tokens", 0))
    except requests.RequestException:
        raise ServiceError(f"{CHAT} 流式传输中断") from None
    finally:
        r.close()
    text = "".join(parts)
    if usage is not None:
        _local.last_usage = usage
        with connect() as db, db.transaction():
            db.execute("INSERT INTO rag.usage_log(model,purpose,total,output) VALUES (%s,%s,%s,%s)",
                       usage)
    if text:
        with connect() as db, db.transaction():
            db.execute("INSERT INTO rag.model_cache VALUES (%s,%s) ON CONFLICT DO NOTHING",
                       (cache, Jsonb({"text": text})))
    return text, ({"total": usage[2], "output": usage[3]} if usage else None), False
