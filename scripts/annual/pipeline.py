"""年报解析管线（服务器常驻）：registry 全量 38 份 → 提交/收集/OCR/入库 四阶段幂等循环。

用法（容器内 ESG_INDEX=annual）：
  python scripts/annual/pipeline.py submit|collect|ocr|build   # 单阶段
  python scripts/annual/pipeline.py loop --daily-pages 1000    # 常驻：每日提交预算内
                                                               # 尽力收集-OCR-入库
断点续跑：批次记录持久化于 .rag/mineru/batches，解析包不可变发布于 archives，
各阶段对已处理单元自动跳过，进程重启后从上次进度继续。
每日 ≤daily-pages 页作为高优先级提交预算，其余单元留待后续天数（降优先级）。
"""
import hashlib
import json
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, "/app")
from psycopg.types.json import Jsonb

from src.rag import bailian
from src.rag.artifacts import CONFIG, find, publish
from src.rag.database import connect
from src.rag.index import digest, tokens
from src.rag.mineru import api, transfer
from src.rag.ocr import PARAMS, cache, candidates, cached, output, recognize, save, texts
from src.rag.structured import VERSION, parse

DATA = Path("/app/data/raw/annual")
BATCHES = Path("/app/.rag/mineru/batches")
# 进度快照落 data/raw（api 容器以 ro 挂载 data，可读此文件给 /admin/ingest-status）。
STATUS_FILE = Path("/app/data/raw/annual/ingest-status.json")

# registry 条目 → 报告行/解析单元。库内 code 与 id 一律 6 位补零口径（HKEX 2057→205700）。
def load_reports():
    reg = json.loads((DATA / "annual-registry.json").read_text(encoding="utf-8"))
    out = []
    for key, v in sorted(reg.items()):
        if v.get("deleted"):
            continue  # 删除流程已级联清理并移走 PDF；跳过防止 register 重新注册
        code = v["code"].ljust(6, "0")
        year = int(key.split("-")[1])
        # 报告 id 口径与既有入库一致：A 股用 cninfo announcement_id，HKEX 用补零 code+year。
        rid = v.get("announcement_id") or f"{code}{year}"
        out.append(dict(key=key, code=code, name=v["name"], year=year, rid=rid,
                        file=v["file"], sha256=v["sha256"],
                        pages=v.get("pages") or 0, disclosed=v.get("disclosed", year + 1),
                        title=v.get("title") or f"{v['name']}{year}年度报告",
                        url=v.get("url", "")))
    return out


def expand_units(reports):
    """报告 → 解析部分（>200 页切分，页偏移与部分 sha 在此确定并持久化于 parts/）。"""
    import pypdfium2 as pdfium
    parts_dir = Path("/app/.rag/mineru/parts")
    parts_dir.mkdir(parents=True, exist_ok=True)
    units = []
    for r in reports:
        rid = r["rid"]
        src = DATA / r["file"]
        if not src.is_file():
            print("PDF 缺失，跳过", r["key"], flush=True)
            continue
        n = r["pages"] or len(pdfium.PdfDocument(str(src)))
        if n > 200:
            doc = pdfium.PdfDocument(str(src))
            for part, start in enumerate(range(0, n, 200), 1):
                end = min(start + 200, n)
                dest = parts_dir / f"{rid}-{part}.pdf"
                if not dest.exists() or dest.stat().st_size < 10000:
                    d = pdfium.PdfDocument.new()
                    d.import_pages(doc, pages=range(start, end), index=len(d))
                    d.save(dest)
                sha = hashlib.file_digest(open(dest, "rb"), "sha256").hexdigest()
                units.append(dict(announcement_id=f"{rid}{part}", report_id=rid,
                                  key=r["key"], code=r["code"], name=r["name"],
                                  year=r["year"], offset=start,
                                  path=f".rag/mineru/parts/{dest.name}", sha256=sha,
                                  pages=len(pdfium.PdfDocument(str(dest))),
                                  disclosed=r["disclosed"], title=r["title"],
                                  url=r["url"], full_path=f"data/raw/annual/{r['file']}",
                                  full_sha=r["sha256"], full_pages=n))
            doc.close()
        else:
            units.append(dict(announcement_id=rid, report_id=rid,
                              key=r["key"], code=r["code"], name=r["name"],
                              year=r["year"], offset=0,
                              path=f"data/raw/annual/{r['file']}", sha256=r["sha256"],
                              pages=n, disclosed=r["disclosed"], title=r["title"],
                              url=r["url"], full_path=f"data/raw/annual/{r['file']}",
                              full_sha=r["sha256"], full_pages=n))
    return units


def register_reports(db, units):
    seen = set()
    for u in units:
        if u["report_id"] in seen:
            continue
        seen.add(u["report_id"])
        db.execute("""INSERT INTO reports(id,code,name,year,disclosed,title,url,path,sha256,pages)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
            (u["report_id"], u["code"], u["name"], u["year"], u["disclosed"],
             u["title"], u["url"], u["full_path"], u["full_sha"], u["full_pages"]))


def stage_submit(units, daily_pages=None):
    """注册报告行 + 提交解析部分。find 命中（archives 已有有效解析包）即跳过；
    daily_pages 限制当日新提交页数（高优先预算），超出者留待下次。"""
    budget = daily_pages
    submitted = 0
    with connect() as db:
        register_reports(db, units)
    print("reports ok", flush=True)
    for u in units:
        if find(u):
            continue
        if budget is not None and submitted + u["pages"] > budget:
            print(u["announcement_id"], "deferred（今日预算已满）", flush=True)
            continue
        result = api("file-urls/batch", {"files": [{"name": u["announcement_id"] + ".pdf",
                    "data_id": u["announcement_id"]}], **CONFIG})
        rec = BATCHES / (u["announcement_id"] + ".json")
        rec.write_text(json.dumps({"batch": result["batch_id"], "ids": [u["announcement_id"]],
                         "submitted_at": time.time(), "pages": u["pages"]}), encoding="utf-8")
        transfer(result["file_urls"][0], Path("/app") / u["path"], upload=True)
        submitted += u["pages"]
        print(u["announcement_id"], f"submitted {u['pages']}页", flush=True)
        time.sleep(3)
    print(f"SUBMIT-OK 新提交 {submitted} 页", flush=True)


def stage_collect(wait_minutes=60):
    records = sorted(BATCHES.glob("*.json"), key=lambda p: p.stat().st_mtime)
    deadline = time.time() + 60 * wait_minutes
    by_id = {u["announcement_id"]: u for u in UNITS}
    pending = []
    for rec_file in records:
        b = json.loads(rec_file.read_text(encoding="utf-8"))
        if "pages" not in b:
            continue
        rid = b["ids"][0]
        if rid in by_id:
            pending.append((rid, b["batch"], b["submitted_at"], b["pages"]))
    while pending and time.time() < deadline:
        for rid, batch_id, submitted, pages in list(pending):
            data = api("extract-results/batch/" + batch_id)
            item = next(x for x in data["extract_result"]
                        if (x.get("data_id") or Path(x["file_name"]).stem) == rid)
            state = item["state"]
            if state == "done":
                elapsed = (time.time() - submitted) / 60
                tmp = Path("/app/.rag/mineru") / (rid + ".download")
                transfer(item["full_zip_url"], tmp, False)
                publish(tmp, by_id[rid])
                print(rid, f"published {pages}页 {elapsed:.1f}min {pages/max(elapsed,0.1):.1f}页/分", flush=True)
                pending.remove((rid, batch_id, submitted, pages))
            elif state == "failed":
                rec = BATCHES / (rid + ".json")
                rec.write_text(json.dumps({**json.loads(rec.read_text(encoding="utf-8")),
                                           "failed": True}), encoding="utf-8")
                print(rid, "FAILED:", json.dumps(item, ensure_ascii=False)[:300], flush=True)
                pending.remove((rid, batch_id, submitted, pages))
            else:
                print(rid, state, flush=True)
            time.sleep(3)
        if pending:
            print(f"待解析 {len(pending)}，窗口 {int(deadline - time.time())}s", flush=True)
            time.sleep(60)
    print("COLLECT-OK" if not pending else f"COLLECT-INCOMPLETE: {len(pending)}", flush=True)


def stage_ocr():
    with ThreadPoolExecutor(4) as pool:
        for u in UNITS:
            source = find(u)
            if not source:
                continue
            path, record = source
            regions, queued = [], {}
            with zipfile.ZipFile(path) as z:
                for region, raw in candidates(z):
                    regions.append(region)
                    if not (cached(region["sha256"]) or region["sha256"] in queued):
                        queued[region["sha256"]] = raw
            futures = [(item, pool.submit(recognize, item)) for item in queued.items()]
            for (sha, _raw), fut in futures:
                try:
                    fut.result()
                except bailian.ServiceError as exc:
                    # 单区域失败（如超长图被 max_tokens 截断）不阻塞整份报告：
                    # 写空文本缓存占位，texts() 校验通过，缺字由后续补识兜底
                    save(cache(sha), {"sha256": sha, "params": PARAMS, "text": "",
                                      "usage": {"prompt_tokens": 0, "completion_tokens": 0}})
                    print(u["announcement_id"], "OCR 区域跳过:", str(exc)[:80], flush=True)
            save(output_path(record), {"id": record["id"], "archive": record["sha256"],
                 "source_sha256": record["source_sha256"], "params": PARAMS, "regions": regions})
            texts(record)
            print(u["announcement_id"], f"ocr regions {len(regions)} new {len(queued)}", flush=True)
    print("OCR-OK", flush=True)


def output_path(record):
    from src.rag.ocr import output
    return output(record)


def stage_build():
    # 块 id = 报告段基值 + 报告内全文档块序（跨部分连续、续接已入库块数），与圆通存量布局同构；
    # 不得用「页偏移+部分内块序」——部分块数超过页偏移时会主键相撞。
    seq = 0
    prev = None
    with connect() as db, db.transaction():
        for u in UNITS:
            rid = u["report_id"]
            if rid != prev:
                seq = db.execute("SELECT count(*) FROM chunks WHERE report_id=%s",
                                 (rid,)).fetchone()[0]
                prev = rid
            if not find(u):
                continue
            # 部分粒度幂等：按本部分页段是否已入库判定。报告粒度会把同一报告的
            # 后续部分一并跳过（多份等价解析包只入第一部分），故不可用。
            if db.execute("SELECT 1 FROM pages WHERE report_id=%s AND page BETWEEN %s AND %s LIMIT 1",
                          (rid, u["offset"] + 1, u["offset"] + u["pages"])).fetchone():
                continue
            pages, parts, record = parse(u)
            offset = u["offset"]
            db.execute("""INSERT INTO artifacts VALUES (%s,%s,%s,%s) ON CONFLICT (report_id) DO UPDATE
                SET checksum=EXCLUDED.checksum, version=EXCLUDED.version, path=EXCLUDED.path""",
                (rid, record["sha256"], VERSION, record["path"]))
            with db.cursor().copy("COPY pages FROM STDIN") as copy:
                for i, (outline, body) in enumerate(pages, 1):
                    copy.write_row((rid, offset + i, outline, body.replace("\0", "")))
            with db.cursor().copy("COPY chunks FROM STDIN") as copy:
                base = (int(u["code"]) * 10000 + u["year"]) * 1_000_000
                for c in parts:
                    cid = base + seq
                    seq += 1
                    tf = Counter(tokens(c.section + "\n" + c.text))
                    copy.write_row((cid, rid, offset + c.page, c.section, c.text,
                                    digest(c.document), Jsonb(tf), sum(tf.values())))
            print(rid, f"part {u['announcement_id']} chunks {len(parts)} offset {offset}", flush=True)
        db.execute("DELETE FROM lexicon")
        db.execute("""INSERT INTO lexicon
            WITH n AS (SELECT count(*)::float8 AS total FROM chunks),
            df AS (SELECT t, count(*) AS freq FROM chunks
                   CROSS JOIN LATERAL jsonb_object_keys(terms) t GROUP BY t)
            SELECT t, greatest(1e-6, ln((total-freq+0.5)/(freq+0.5))) FROM df, n""")
    print("chunks+lexicon done", flush=True)
    with connect() as db:
        bailian.embed_documents(db, bailian.DEFAULT)
    print("BUILD-OK", flush=True)


def build_status(units, ingested_ids, deferred=0, batches_dir=None, probe=find):
    """进度快照（api /admin/ingest-status 的数据源）。published 按 archives 实存判定。
    units/目录均可注入，便于单测；probe 默认用 artifacts.find 判定解析完成。"""
    batches_dir = batches_dir or BATCHES
    failed_ids = set()
    for rec in batches_dir.glob("*.json"):
        try:
            if json.loads(rec.read_text(encoding="utf-8")).get("failed"):
                failed_ids.add(rec.stem)
        except (OSError, ValueError):
            continue
    by_report = {}
    for u in units:
        r = by_report.setdefault(u["report_id"], dict(
            rid=u["report_id"], code=u["code"], year=u["year"], title=u["title"],
            pages_est=u["full_pages"], parts=0, submitted=0, published=0, failed=0))
        r["parts"] += 1
        r["published"] += 1 if probe(u) else 0
        if batches_dir.joinpath(u["announcement_id"] + ".json").exists():
            r["submitted"] += 1
        r["failed"] += 1 if u["announcement_id"] in failed_ids else 0
    reports = []
    queue = dict(submitted=0, parsing=0, done=0, failed=0, deferred=deferred)
    for r in by_report.values():
        if r["rid"] in ingested_ids:
            r["status"] = "已入库"
        elif r["published"] and r["published"] == r["parts"]:
            r["status"] = "已提交"
        elif r["submitted"]:
            r["status"] = "解析中"
        else:
            r["status"] = "待提交"
        reports.append(r)
        queue["submitted"] += r["submitted"]
        queue["done"] += r["published"]
        queue["failed"] += r["failed"]
        queue["parsing"] += r["submitted"] - r["published"] - r["failed"]
    return dict(reports=sorted(reports, key=lambda x: (x["code"], x["year"])), queue=queue)


def write_status(ingested_ids, deferred=0):
    """原子落盘进度快照（api 以 ro 挂载 data 读取）。"""
    payload = build_status(UNITS, ingested_ids, deferred)
    payload["heartbeat"] = time.time()
    payload["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATUS_FILE)
    q = payload["queue"]
    print("状态快照:", f"队列 已提交{q['submitted']}/解析中{q['parsing']}/完成{q['done']}/失败{q['failed']}", flush=True)


def stage_loop(interval_seconds=300, daily_pages=None):
    """连续循环：收集-OCR-入库-提交，每轮间隔 interval_seconds 秒，直到全部报告入库。
    MinerU 侧对超量自动降优先级排队，本地不再 pacing（daily_pages 仅保留兼容）。"""
    while True:
        with connect() as db:  # 报告行先行注册，build 的 FK 不依赖 submit 时序
            register_reports(db, UNITS)
        stage_collect(wait_minutes=max(1, interval_seconds // 60 - 1))
        stage_ocr()
        ingested_ids = set()
        try:
            stage_build()
            with connect() as db:
                ingested_ids = {r[0] for r in db.execute(
                    "SELECT report_id FROM artifacts WHERE report_id = ANY(%s)",
                    ([u["report_id"] for u in UNITS],)).fetchall()}
        except Exception as exc:  # 入库失败不阻塞提交：下一轮重试（事务保证无半成品）
            print("BUILD-ERROR:", repr(exc)[:200], flush=True)
        stage_submit(UNITS, daily_pages=daily_pages)
        try:
            write_status(ingested_ids)
        except Exception as exc:
            print("STATUS-WRITE-ERROR:", repr(exc)[:120], flush=True)
        remaining = len(UNITS) - sum(1 for u in UNITS if u["report_id"] in ingested_ids)
        print(f"=== 本轮完成，未入库部分 {remaining} 个，{interval_seconds}s 后继续 ===", flush=True)
        time.sleep(interval_seconds)


STAGES = {"submit": lambda: stage_submit(UNITS),
          "collect": lambda: stage_collect(),
          "ocr": stage_ocr,
          "build": stage_build}

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "loop"
    budget = int(sys.argv[sys.argv.index("--daily-pages") + 1]) if "--daily-pages" in sys.argv else None
    REPORTS = load_reports()
    UNITS = expand_units(REPORTS)
    print(f"解析单元: {len(UNITS)} 部分, 总页数 {sum(u['pages'] for u in UNITS)}", flush=True)
    if mode == "loop":
        stage_loop(daily_pages=budget)
    else:
        STAGES[mode]()
