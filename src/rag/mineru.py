"""MinerU 官方精准解析。批次落盘后才上传，控制台仅打印公告 ID 和状态。"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import requests

from .corpus import reports, source_path
from .artifacts import CONFIG, OUT, find, key, publish

BATCHES = OUT / "batches"
API = "https://mineru.net/api/v4/"


class Stop(Exception):
    pass


def api(endpoint, payload=None):
    token = os.environ.get("MINERU_API_TOKEN")
    if not token:
        raise Stop("未配置 MinerU 令牌")
    if not re.fullmatch(r"file-urls/batch|extract-results/batch/[\w-]+", endpoint):
        raise Stop("异常任务 ID")
    with requests.Session() as client:
        client.trust_env = False
        response = client.request("POST" if payload else "GET", API + endpoint, json=payload,
                                  headers={"Authorization": "Bearer " + token},
                                  timeout=(15, 60), allow_redirects=False)
    if response.status_code in (401, 403):
        raise Stop("认证失败，已停止")
    if response.status_code != 200:
        raise Stop(f"官方接口 HTTP {response.status_code}，请稍后续跑")
    result = response.json()
    if result.get("code") != 0:
        code = str(result.get("code"))
        raise Stop("官方接口返回错误码 " + (code if re.fullmatch(r"[-0-9A-Za-z]{1,16}", code) else "未知"))
    return result["data"]


def transfer(url, path, upload):
    # 签名地址单独使用无认证会话，拒绝重定向和本机代理 / netrc。
    target = urlsplit(url)
    if target.scheme != "https" or target.username or not target.hostname:
        raise Stop("签名地址异常")
    for attempt in range(3):
        try:
            with requests.Session() as client:
                client.trust_env = False
                opts = dict(timeout=(20, 240), allow_redirects=False)
                if upload:
                    with path.open("rb") as f:
                        response = client.put(url, data=f, **opts)
                    if response.status_code == 200:
                        return
                else:
                    with client.get(url, stream=True, **opts) as response:
                        if response.status_code == 200:
                            temp = path.with_suffix(".partial")
                            with temp.open("wb") as f:
                                for part in response.iter_content(1024 * 256):
                                    f.write(part)
                            with zipfile.ZipFile(temp) as z:
                                if z.testzip() is not None:
                                    raise zipfile.BadZipFile()
                            temp.replace(path)
                            return
                if response.status_code < 500:
                    raise Stop(f"传输 HTTP {response.status_code}，请稍后续跑")
        except (requests.RequestException, zipfile.BadZipFile):
            pass
        time.sleep(5 * (attempt + 1))
    raise Stop("传输重试用尽")


def submit(ids, rows):
    for rid in ids:
        path = source_path(rows[rid])
        with path.open("rb") as f:
            if (hashlib.file_digest(f, "sha256").hexdigest() != rows[rid]["sha256"]
                    or path.stat().st_size > 200_000_000 or int(rows[rid]["pages"]) > 200):
                raise Stop(f"原件校验失败 {rid}")
    result = api("file-urls/batch", {"files": [{"name": rid + ".pdf", "data_id": rid} for rid in ids],
                 **CONFIG})
    batch = {"batch": result["batch_id"], "ids": ids, "keys": {i: key(rows[i]) for i in ids}}
    record = BATCHES / (uuid4().hex + ".json")
    record.write_text(json.dumps(batch), encoding="utf-8")

    def send(item):
        rid, url = item
        try:
            transfer(url, source_path(rows[rid]), True)
            print(rid, "已上传")
        except Stop as error:
            print(rid, error)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(send, zip(ids, result["file_urls"], strict=True)))
    return batch


def collect(batch, missing, rows):
    pending = missing.intersection(batch["ids"])
    if not pending:
        return set()
    data = api("extract-results/batch/" + batch["batch"])
    for item in data["extract_result"]:
        rid = item.get("data_id") or Path(item["file_name"]).stem
        if rid not in pending:
            continue
        state = item["state"]
        if state == "done":
            path = OUT / (uuid4().hex + ".download")
            transfer(item["full_zip_url"], path, False)
            publish(path, rows[rid])
            missing.remove(rid)
            print(rid, "已保存")
        elif state in ("failed", "waiting-file"):
            print(rid, state)
            pending.remove(rid)
    return pending & missing


def run(pilot=False, retry=False, offline=False, resume_only=False, wait_minutes=30):
    BATCHES.mkdir(parents=True, exist_ok=True)
    rows = {r["announcement_id"]: r for r in reports()}
    if pilot:
        rows = dict(list(rows.items())[:1])
    missing = {rid for rid in rows if not find(rows[rid], repair=True)}
    if offline or not missing:
        print("离线检验，已保存", len(rows)-len(missing), "缺少", len(missing), "远程请求 0")
        if missing:
            sys.exit(2)
        return
    batches = [json.loads(p.read_text(encoding="utf-8-sig")) for p in
               sorted(BATCHES.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)]
    seen = set()
    waiting = []
    for batch in batches:
        batch["ids"] = [i for i in batch["ids"] if i in rows and batch["keys"][i] == key(rows[i])]
        if missing.intersection(batch["ids"]) - seen:
            active = collect(batch, missing, rows)
            if active:
                waiting.append(batch)
            seen.update(active if retry else batch["ids"])
            time.sleep(3)
    fresh = [] if resume_only else [rid for rid in rows if rid in missing - seen]
    for start in range(0, len(fresh), 10):
        waiting.append(submit(fresh[start:start+10], rows))
        time.sleep(5)
    # 官方优先级用尽后仍可能排队。适时交还控制权，下次只拉取未完成文件。
    end = time.monotonic() + 60 * wait_minutes
    while waiting and time.monotonic() < end:
        remaining = []
        for batch in waiting:
            if collect(batch, missing, rows):
                remaining.append(batch)
            time.sleep(3)
        waiting = remaining
        print(f"已缓存 {len(rows)-len(missing)}/{len(rows)}，待查 {len(waiting)} 批")
        if waiting:
            time.sleep(90 if wait_minutes > 60 else 20)
    print("未完成", len(missing), "份", sum(int(rows[k]["pages"]) for k in missing), "页")
    if missing:
        sys.exit(2)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--pilot", action="store_true")
    cli.add_argument("--retry", action="store_true", help="核实前次上传失败后重提失败文件")
    cli.add_argument("--offline", action="store_true", help="仅校验归档并修复缺失清单")
    cli.add_argument("--resume-only", action="store_true", help="只查已提交任务，绝不上传")
    cli.add_argument("--wait-minutes", type=int, default=30)
    args = cli.parse_args()
    if not 0 <= args.wait_minutes <= 1440:
        cli.error("等待窗口需在 0 到 1440 分钟内")
    try:
        run(args.pilot, args.retry, args.offline, args.resume_only, args.wait_minutes)
    except Stop as error:
        sys.exit(str(error))
    except Exception as error:
        # 异常字符串和回溯可能出现短时签名 URL。
        sys.exit("解析中断，已保留批次。错误类别 " + type(error).__name__)
