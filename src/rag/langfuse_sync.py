"""只把已冻结实验的脱敏摘要同步给明确配置的本机 Langfuse。

写入主路径为协调者在本机 4.91.0 实测可用的 OTLP 接口；数据集、条目与得分使用
带确定性 ID 的公开接口（ID 相同即覆盖，重跑不产生重复数据）。写入后按
traceId 回读确认；重跑时已确认的 span 跳过写入，仅补齐缺失分数。任何一步
失败都保留本地结果，并注明双方状态差异。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time

import requests

from .corpus import CACHE
from .experiment import FROZEN

# 容器内默认指向宿主机回环；LANGFUSE_HOST 仅供指向本机其他实例时覆盖。
DEFAULT_HOST = "http://host.docker.internal:3001"


def stable(*args):
    return hashlib.sha256("|".join(args).encode()).hexdigest()[:32]


def session():
    public = os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret = os.environ.get("LANGFUSE_SECRET_KEY")
    if not (public and secret):
        raise ValueError("未配置本项目专用 LANGFUSE_PUBLIC_KEY 和 LANGFUSE_SECRET_KEY，"
                         "保留本地结果，未发起请求")
    host = os.environ.get("LANGFUSE_HOST", DEFAULT_HOST).rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?", host):
        raise ValueError("LANGFUSE_HOST 必须是不带路径的 http(s) 本机地址")
    client = requests.Session()
    client.trust_env = False
    client.auth = (public, secret)
    return client, host + "/api/public/"


class Endpoint:
    """requests.Session 没有 base_url，显式拼接完整 URL，避免相对路径外泄。"""

    def __init__(self, client, base):
        self.client = client
        self.base = base

    def request(self, method, path, **kwargs):
        return self.client.request(method, self.base + path,
                                   allow_redirects=False, timeout=(4, 20), **kwargs)


def rejected(payload):
    """HTTP 207/200 响应中 server 端部分拒绝的明细。"""
    if not isinstance(payload, dict):
        return []
    errors = payload.get("errors") or []
    partial = payload.get("partialSuccess") or {}
    return [str(e) for e in errors] + [str(partial[k]) for k in
            ("rejectedSpans", "rejectedItems") if partial.get(k)]


def call(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.status_code in (401, 403):
        raise ValueError(f"本机 Langfuse 授权失败 HTTP {response.status_code}，"
                         "请核对项目专用密钥，保留本地结果")
    payload = response.json() if response.content else {}
    if response.status_code == 404:
        return None
    if not 200 <= response.status_code < 300 or rejected(payload):
        detail = "；".join(rejected(payload)) if rejected(payload) else ""
        raise ValueError(f"本机 Langfuse HTTP {response.status_code} {path} "
                         f"部分或全部被拒 {detail}，已停止，可重跑补齐".strip())
    return payload


def payloads(run, row):
    # 显式白名单。即使本地记录含问题、原文、回答，也只同步不可逆摘要和数值。
    dataset = "esg-" + run["name"].split("-")[0] + "-" + run["dataset_sha256"][:16]
    name = run["name"] + "-" + row["arm"]
    item_id = stable(dataset, row["question_sha256"])
    trace = stable(name, item_id)
    item = {"id": item_id, "datasetName": dataset, "input": {"digest": row["question_sha256"]},
            "expectedOutput": {"evidence_units": row["units"]}}
    results = {"context_tokens": row["tokens"], "retrieval_ms": row["retrieval_ms"],
               "expand_ms": row["expand_ms"], **row["scores"]}
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
               and re.fullmatch("[a-z0-9_@]+", k) for k, v in results.items()):
        raise ValueError("存在非数值实验指标")
    metadata = {"protocol": FROZEN, "corpus": run["corpus_sha256"],
                "reports": run["reports"], "strategy": row["arm"]}
    return item, name, trace, results, metadata


def ensure_dataset(client, name):
    # 幂等：已存在直接复用，404 才创建。
    found = call(client, "get", "v2/datasets/" + name)
    if found:
        return found["id"]
    return call(client, "post", "v2/datasets", json={"name": name})["id"]


def span_confirmed(client, trace, span):
    data = call(client, "get", "v2/observations", params={"traceId": trace, "limit": 50})
    return bool(data) and any(item.get("id") == span for item in data.get("data", []))


def read_back(client, trace, span):
    # OTLP 接收是异步的，回读到该 span 才算写入确认。
    for attempt in range(6):
        if span_confirmed(client, trace, span):
            return True
        time.sleep(min(1.5 * 2 ** attempt, 15))
    return False


def confirm_scores(client, ids):
    """逐个按 ID 回读得分，返回（已确认数, 未确认 ID）。未确认仍视为已发送。"""
    missing = list(ids)
    for attempt in range(4):
        for sid in list(missing):
            data = call(client, "get", "v3/scores", params={"id": sid, "limit": 10})
            if any(item.get("id") == sid for item in data.get("data", [])):
                missing.remove(sid)
        if not missing:
            break
        time.sleep(min(2 * 2 ** attempt, 15))
    return len(ids) - len(missing), missing


def sync(folder):
    # 支持原生 <原名>-rescore：身份与原名一致，分数按相同 ID 覆盖为校正值。
    rescored = folder.endswith("-rescore")
    base = folder[:-len("-rescore")] if rescored else folder
    if not re.fullmatch(r"(?:baseline|blind|dev)-[0-9a-f]{10}-[0-9a-f]{10}-[0-9a-f]{8}(?:-qa)?",
                        base):
        raise ValueError("实验名格式错误")
    root = (CACHE / "experiments").resolve()
    path = (root / folder).resolve()
    if not path.is_relative_to(root):
        raise ValueError("非法实验目录")
    run = json.loads((path / "run.json").read_text(encoding="utf-8"))
    stage = base.split("-")[0]
    if run["protocol_sha256"] != FROZEN or run["name"] != base:
        raise ValueError("实验标识或版本错误")
    marker = run.get("rescore") or {}
    if rescored:
        if marker.get("from") != base or marker.get("mode") not in ("citation", "full"):
            raise ValueError("校正来源与目录不一致")
    elif marker:
        # 带校正标记的 run.json 必须放在 <原名>-rescore 目录，防止身份混用。
        raise ValueError("校正输出必须放在 <原名>-rescore 目录")
    if not rescored and (root / (base + "-rescore")).exists():
        # 已有校正版本时再同步原始评分，会把旧平铺分覆盖回服务端。
        raise ValueError(f"存在 {base}-rescore，请同步校正版本而不是原始评分")
    if bool(run.get("blind")) != (stage == "blind"):
        raise ValueError("实验类型与名称不一致")
    if run.get("generated", False) != base.endswith("-qa"):
        raise ValueError("生成标记与实验名不一致")
    if not run.get("complete"):
        raise ValueError("仅同步语料完备的实验，开发子集结果保留在本地")
    for key in ("corpus_sha256", "dataset_sha256"):
        if not re.fullmatch("[a-f0-9]{64}", run[key]):
            raise ValueError("实验摘要无效")
    arms = run.get("arms") or [k for k in ("baseline", "A", "B") if k in run.get("summary", {})]
    if not arms:  # 更旧的记录连 summary 分组都没有，无法核实分组
        raise ValueError("run.json 缺少分组信息")
    files = sorted(p.stem for p in path.glob("*.jsonl") if p.stem in ("baseline", "A", "B"))
    if sorted(arms) != files:
        raise ValueError(f"实验分组与逐题文件不一致 {sorted(arms)} / {files}")
    if (arms != ["baseline"] if stage == "baseline" else sorted(arms) != ["A", "B"]):
        raise ValueError("实验分组与名称不一致")
    rows = {}
    for arm in arms:
        rows[arm] = [json.loads(line) for line
                     in (path / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines()]
    # 排除题说明该批次并非完整口径，整批拒绝而不是静默跳过。
    if any(row["excluded"] for group in rows.values() for row in group):
        raise ValueError("实验含排除题，语料与口径不完整，保留本地结果")

    client = Endpoint(*session())
    dataset = "esg-" + stage + "-" + run["dataset_sha256"][:16]
    dataset_id = ensure_dataset(client, dataset)
    total = sum(map(len, rows.values()))
    done = sent = skipped = score_ok = score_total = 0
    try:
        for arm in arms:
            for row in rows[arm]:
                if row["arm"] != arm or not re.fullmatch("[a-f0-9]{64}", row["question_sha256"]):
                    raise ValueError("无效实验行")
                item, name, trace, results, meta = payloads(run, row)
                span = stable(trace, "span")[:16]
                if span_confirmed(client, trace, span):
                    skipped += 1  # 服务端已确认存在，本轮不再发送 span
                else:
                    if arm == arms[0]:
                        # 条目按 ID 覆盖；数据集条目不属于某一臂，只在首臂登记一次。
                        call(client, "post", "dataset-items", json=item)
                    attrs = {"langfuse.experiment.id": stable(name),
                             "langfuse.experiment.name": name,
                             "langfuse.experiment.dataset.id": dataset_id,
                             "langfuse.experiment.item.id": item["id"],
                             "langfuse.experiment.item.root_observation_id": span,
                             "langfuse.observation.input": json.dumps(item["input"]),
                             "langfuse.observation.output": json.dumps(results),
                             "langfuse.trace.name": name,
                             **{"langfuse.experiment.metadata." + k: str(v) for k, v in meta.items()}}
                    end = time.time_ns()
                    span_data = {"traceId": trace, "spanId": span, "name": name, "kind": 1,
                                 "startTimeUnixNano": str(end - int(row["retrieval_ms"] * 1e6)),
                                 "endTimeUnixNano": str(end),
                                 "attributes": [{"key": k, "value": {"stringValue": v}}
                                                for k, v in attrs.items()]}
                    call(client, "post", "otel/v1/traces", json={"resourceSpans": [
                        {"scopeSpans": [{"spans": [span_data]}]}]})
                    sent += 1
                # 分数接口要求数组；按确定性 ID 重复提交即覆盖，可单独补齐缺失项。
                call(client, "post", "scores", json=[
                    {"id": stable(trace, key), "traceId": trace, "name": key, "value": value}
                    for key, value in results.items()])
                score_total += len(results)
                if not read_back(client, trace, span):
                    raise ValueError(f"回读未确认 {trace}，请检查服务端摄取队列")
                matched, missing = confirm_scores(client, list(stable(trace, k) for k in results))
                score_ok += matched
                if missing:
                    print("得分已发送未回读确认", len(missing), "条 trace", trace, flush=True)
                done += 1
                if done % 25 == 0:
                    print("已同步", done, "条", flush=True)
    finally:
        if done < total:
            print(f"已处理 {done}/{total} 条后停止；双方状态不一致，重跑同一命令会按相同 ID 补齐，不会重复")
    print(f"span 新增发送 {sent} 条，跳过服务端已确认 {skipped} 条，回读确认 {done}/{total} 条")
    if score_ok == score_total:
        print(f"得分回读确认 {score_ok}/{score_total}")
    else:
        print(f"得分回读确认 {score_ok}/{score_total}，其余已发送不可验证，可稍后重跑补核")
    print("本机实验同步完成", done, "条")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("run")
    try:
        sync(cli.parse_args().run)
    except (requests.RequestException, OSError, KeyError, TypeError) as error:
        sys.exit("同步失败，已保留本地结果 " + type(error).__name__)
    except ValueError as error:
        sys.exit(str(error))
