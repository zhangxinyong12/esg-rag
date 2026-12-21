"""只把已冻结实验的脱敏摘要同步给明确配置的本机 Langfuse。

写入主路径为协调者在本机 4.91.0 实测可用的 OTLP 接口；数据集、条目与得分使用
带确定性 ID 的公开接口（ID 相同即覆盖，重跑不产生重复数据）。写入后按
traceId 回读确认。任何一步失败都保留本地结果，并注明双方状态差异。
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
    client.base_url = host + "/api/public/"
    return client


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


def call(client, method, path, **kwargs):
    response = client.request(method, path, allow_redirects=False, timeout=(4, 20), **kwargs)
    if not 200 <= response.status_code < 300:
        if response.status_code in (401, 403):
            raise ValueError(f"本机 Langfuse 授权失败 HTTP {response.status_code}，"
                             "请核对项目专用密钥，保留本地结果")
        raise ValueError(f"本机 Langfuse HTTP {response.status_code} {path}，已停止")
    return response.json() if response.content else {}


def ensure_dataset(client, name):
    # 幂等：已存在直接复用，404 才创建。
    probe = client.get("v2/datasets/" + name, allow_redirects=False, timeout=(4, 20))
    if probe.status_code == 200:
        return probe.json()["id"]
    if probe.status_code != 404:
        raise ValueError(f"本机 Langfuse HTTP {probe.status_code}，已停止")
    return call(client, "post", "v2/datasets", json={"name": name})["id"]


def read_back(client, trace, span):
    # OTLP 接收是异步的，回读到该 span 才算写入确认。
    for attempt in range(6):
        data = call(client, "get", "v2/observations", params={"traceId": trace, "limit": 50})
        if any(item.get("id") == span for item in data.get("data", [])):
            return True
        time.sleep(min(1.5 * 2 ** attempt, 15))
    return False


def sync(folder):
    if not re.fullmatch(r"(?:baseline|blind|dev)-[0-9a-f]{10}-[0-9a-f]{10}-[0-9a-f]{8}(?:-qa)?",
                        folder):
        raise ValueError("实验名格式错误")
    root = (CACHE / "experiments").resolve()
    path = (root / folder).resolve()
    if not path.is_relative_to(root):
        raise ValueError("非法实验目录")
    run = json.loads((path / "run.json").read_text(encoding="utf-8"))
    stage = folder.split("-")[0]
    if run["protocol_sha256"] != FROZEN or run["name"] != folder:
        raise ValueError("实验标识或版本错误")
    if bool(run.get("blind")) != (stage == "blind"):
        raise ValueError("实验类型与名称不一致")
    if not run.get("complete"):
        raise ValueError("仅同步语料完备的实验，开发子集结果保留在本地")
    for key in ("corpus_sha256", "dataset_sha256"):
        if not re.fullmatch("[a-f0-9]{64}", run[key]):
            raise ValueError("实验摘要无效")
    arms = run["arms"]
    if (arms != ["baseline"] if stage == "baseline" else sorted(arms) != ["A", "B"]):
        raise ValueError("实验分组与名称不一致")
    rows = {}
    for arm in arms:
        rows[arm] = [json.loads(line) for line
                     in (path / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines()]
    # 排除题说明该批次并非完整口径，整批拒绝而不是静默跳过。
    if any(row["excluded"] for group in rows.values() for row in group):
        raise ValueError("实验含排除题，语料与口径不完整，保留本地结果")

    client = session()
    dataset = "esg-" + stage + "-" + run["dataset_sha256"][:16]
    dataset_id = ensure_dataset(client, dataset)
    done = 0
    try:
        for arm in arms:
            for row in rows[arm]:
                if row["arm"] != arm or not re.fullmatch("[a-f0-9]{64}", row["question_sha256"]):
                    raise ValueError("无效实验行")
                item, name, trace, results, meta = payloads(run, row)
                if arm == arms[0]:
                    # 条目按 ID 覆盖；数据集条目不属于某一臂，只在首臂登记一次。
                    call(client, "post", "dataset-items", json=item)
                span = stable(trace, "span")[:16]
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
                sent = call(client, "post", "otel/v1/traces", json={"resourceSpans": [
                    {"scopeSpans": [{"spans": [span_data]}]}]})
                if sent.get("errors") or sent.get("partialSuccess", {}).get("rejectedSpans"):
                    raise ValueError("实验服务拒绝部分事件，请核对授权与版本")
                # 得分接口要求数组；按确定性 ID 重复提交即覆盖。
                call(client, "post", "scores", json=[
                    {"id": stable(trace, key), "traceId": trace, "name": key, "value": value}
                    for key, value in results.items()])
                if not read_back(client, trace, span):
                    raise ValueError(f"回读未确认 {trace}，请检查服务端摄取队列")
                done += 1
                if done % 25 == 0:
                    print("已同步", done, "条", flush=True)
    finally:
        if done and done < sum(map(len, rows.values())):
            print(f"已写入 {done} 条后停止；双方状态不一致，重跑同一命令会按相同 ID 补齐，不会重复")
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
