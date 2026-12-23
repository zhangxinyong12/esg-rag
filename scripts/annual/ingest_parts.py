"""年报试点入库 v3：切分部分提交/解析/OCR/切块/嵌入（容器内 ESG_INDEX=annual）。
页码引用映射到全文档物理页（p2 的块页码 = 200 + 页内序号）。"""
import json, sys, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, "/app")
from psycopg.types.json import Jsonb

from src.rag import bailian
from src.rag.artifacts import CONFIG, publish, find
from src.rag.mineru import api, transfer
from src.rag.ocr import candidates, recognize, cached, save, output, texts, PARAMS
from src.rag.structured import parse, VERSION
from src.rag.database import connect
from src.rag.index import digest, tokens

REPORTS = [
    dict(announcement_id="1223374217", code="600233", name="圆通速递", year=2024,
         title="圆通速递股份有限公司2024年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2025-04-29/1223374217.PDF",
         sha256="84d0eb6b1e97dc8a799e0d148c389b78348aaa8c8c92dbbdf1c9037f63d29e13",
         pages=301, disclosed=2025),
    dict(announcement_id="1225153858", code="600233", name="圆通速递", year=2025,
         title="圆通速递股份有限公司2025年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2026-04-23/1225153858.PDF",
         sha256="d14fd26f26fff7967b381b808190da9e98f1a7d79dc93f7f56c0929d550a2ed7",
         pages=305, disclosed=2026),
]

# 切分部分：每部分 ≤200 页；offset = 该部分在全文档中的起始页偏移（0 基）。
PARTS = [
    dict(announcement_id="12233742171", report_id="1223374217", year=2024, pages=200, offset=0,
         path="data/raw/annual/600233-2024-annual-p1.pdf",
         sha256="8795f751a2b306721370f6689cc8f62b410ff7e3fec4b8c987186ceece33f3b4"),
    dict(announcement_id="12233742172", report_id="1223374217", year=2024, pages=101, offset=200,
         path="data/raw/annual/600233-2024-annual-p2.pdf",
         sha256="6486f8125700a751fd011e2d1289e597903d9101cda22534e50dca89bea1bf19"),
    dict(announcement_id="12251538581", report_id="1225153858", year=2025, pages=200, offset=0,
         path="data/raw/annual/600233-2025-annual-p1.pdf",
         sha256="12190c715c54a0d3c8bf5b0567a69a578a49d15409414bef272ef4e7c59c7411"),
    dict(announcement_id="12251538582", report_id="1225153858", year=2025, pages=105, offset=200,
         path="data/raw/annual/600233-2025-annual-p2.pdf",
         sha256="d46b5f43c6dea980a360129173a5802b72f4e57c42769ee9a33065992062dcbb"),
]

BATCHES = Path("/app/.rag/mineru/batches")
BATCHES.mkdir(parents=True, exist_ok=True)

# 0. 全文档报告行（已插入过的跳过）
with connect() as db:
    for r in REPORTS:
        db.execute("""INSERT INTO reports(id,code,name,year,disclosed,title,url,path,sha256,pages)
            VALUES (%(announcement_id)s,%(code)s,%(name)s,%(year)s,%(disclosed)s,%(title)s,
            %(url)s,%(path)s,%(sha256)s,%(pages)s) ON CONFLICT (id) DO NOTHING""",
            dict(r, url=r["url"], path=f"data/raw/annual/600233-{r['year']}-annual.pdf"))
print("report rows ok", flush=True)

# 1. 逐部分：提交 → 上传 → 轮询 → publish（记录提交→完成耗时供扩量规划）
quota_deferred = []
for part in PARTS:
    if find(part):
        print(part["announcement_id"], "artifact exists", flush=True)
        continue
    try:
        result = api("file-urls/batch", {"files": [{"name": part["announcement_id"] + ".pdf", "data_id": part["announcement_id"]}], **CONFIG})
    except SystemExit as e:
        if "页" in str(e) or "上限" in str(e) or "limit" in str(e).lower():
            print(part["announcement_id"], "QUOTA-DEFER:", e, flush=True)
            quota_deferred.append(part["announcement_id"])
            continue
        raise
    record_file = BATCHES / (part["announcement_id"] + ".json")
    record_file.write_text(json.dumps({"batch": result["batch_id"], "ids": [part["announcement_id"]],
                             "submitted_at": time.time()}), encoding="utf-8")
    submitted = time.time()
    transfer(result["file_urls"][0], Path("/app") / part["path"], upload=True)
    print(part["announcement_id"], "uploaded", flush=True)
    deadline = time.time() + 7200
    while time.time() < deadline:
        data = api("extract-results/batch/" + result["batch_id"])
        item = next(x for x in data["extract_result"]
                    if (x.get("data_id") or Path(x["file_name"]).stem) == part["announcement_id"])
        state = item["state"]
        if state == "done":
            elapsed = time.time() - submitted
            tmp = Path("/app/.rag/mineru") / (part["announcement_id"] + ".download")
            transfer(item["full_zip_url"], tmp, False)
            publish(tmp, part)
            print(part["announcement_id"], f"done elapsed={elapsed/60:.1f}min pages={part['pages']} "
                  f"throughput={part['pages']/(elapsed/60):.1f}页/分", flush=True)
            break
        if state == "failed":
            print(part["announcement_id"], "FAILED:", json.dumps(item, ensure_ascii=False)[:400], flush=True)
            raise SystemExit(f"parse failed {part['id']}")
        time.sleep(30)
    else:
        print(part["announcement_id"], "TIMEOUT（排队中，可续跑收集）", flush=True)
        sys.exit(3)
if quota_deferred:
    raise SystemExit(f"QUOTA-DEFER: {quota_deferred} 明日配额重置后重跑")

# 2. OCR + 切块 + 嵌入
with connect() as db, db.transaction():
    for part in PARTS:
        rid = part["report_id"]
        pages, parts, record = parse(part)
        offset = part["offset"]
        db.execute("INSERT INTO artifacts VALUES (%s,%s,%s,%s) ON CONFLICT (report_id) DO UPDATE "
                   "SET checksum=EXCLUDED.checksum, version=EXCLUDED.version, path=EXCLUDED.path",
                   (rid, record["sha256"], VERSION, record["path"]))
        with db.cursor().copy("COPY pages FROM STDIN") as copy:
            for i, (outline, body) in enumerate(pages, 1):
                copy.write_row((rid, offset + i, outline, body.replace("\0", "")))
        with db.cursor().copy("COPY chunks FROM STDIN") as copy:
            for i, c in enumerate(parts):
                cid = (int(c.code) * 10000 + c.year) * 1_000_000 + offset + i
                tf = Counter(tokens(c.section + "\n" + c.text))
                copy.write_row((cid, rid, offset + c.page, c.section, c.text, digest(c.document),
                                Jsonb(tf), sum(tf.values())))
        print(rid, f"part {part['id']} chunks {len(parts)} (offset {offset})", flush=True)
    db.execute("DELETE FROM lexicon")
    db.execute("""INSERT INTO lexicon
        WITH n AS (SELECT count(*)::float8 AS total FROM chunks),
        df AS (SELECT t, count(*) AS freq FROM chunks
               CROSS JOIN LATERAL jsonb_object_keys(terms) t GROUP BY t)
        SELECT t, greatest(1e-6, ln((total-freq+0.5)/(freq+0.5))) FROM df, n""")
print("chunks+lexicon done", flush=True)

with connect() as db:
    bailian.embed_documents(db, bailian.DEFAULT)
print("INGEST-OK", flush=True)
