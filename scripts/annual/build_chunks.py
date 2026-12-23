"""年报试点 P2：按部分 OCR 补识别 + structured 切块入库（页偏移合并）+ lexicon + embeddings。"""
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import zipfile

sys.path.insert(0, "/app")
from psycopg.types.json import Jsonb

from src.rag import bailian
from src.rag.artifacts import find
from src.rag.ocr import candidates, recognize, cached, save, output, texts, PARAMS
from src.rag.structured import parse, VERSION
from src.rag.database import connect
from src.rag.index import digest, tokens

PARTS = [
    dict(announcement_id="12233742171", report_id="1223374217", year=2024, pages=200, offset=0,
         code="600233", name="圆通速递", disclosed=2025,
         title="圆通速递股份有限公司2024年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2025-04-29/1223374217.PDF",
         path="data/raw/annual/600233-2024-annual-p1.pdf",
         sha256="8795f751a2b306721370f6689cc8f62b410ff7e3fec4b8c987186ceece33f3b4"),
    dict(announcement_id="12233742172", report_id="1223374217", year=2024, pages=101, offset=200,
         code="600233", name="圆通速递", disclosed=2025,
         title="圆通速递股份有限公司2024年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2025-04-29/1223374217.PDF",
         path="data/raw/annual/600233-2024-annual-p2.pdf",
         sha256="6486f8125700a751fd011e2d1289e597903d9101cda22534e50dca89bea1bf19"),
    dict(announcement_id="12251538581", report_id="1225153858", year=2025, pages=200, offset=0,
         code="600233", name="圆通速递", disclosed=2026,
         title="圆通速递股份有限公司2025年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2026-04-23/1225153858.PDF",
         path="data/raw/annual/600233-2025-annual-p1.pdf",
         sha256="12190c715c54a0d3c8bf5b0567a69a578a49d15409414bef272ef4e7c59c7411"),
    dict(announcement_id="12251538582", report_id="1225153858", year=2025, pages=105, offset=200,
         code="600233", name="圆通速递", disclosed=2026,
         title="圆通速递股份有限公司2025年年度报告",
         url="http://static.cninfo.com.cn/finalpage/2026-04-23/1225153858.PDF",
         path="data/raw/annual/600233-2025-annual-p2.pdf",
         sha256="d46b5f43c6dea980a360129173a5802b72f4e57c42769ee9a33065992062dcbb"),
]

for part in PARTS:
    source = find(part)
    assert source, f"artifact missing {part['announcement_id']}（先跑 P1）"
    path, record = source
    regions, queued = [], {}
    with zipfile.ZipFile(path) as z:
        for region, raw in candidates(z):
            regions.append(region)
            if not (cached(region["sha256"]) or region["sha256"] in queued):
                queued[region["sha256"]] = raw
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(recognize, queued.items()))
    save(output(record), {"id": record["id"], "archive": record["sha256"],
         "source_sha256": record["source_sha256"], "params": PARAMS, "regions": regions})
    texts(record)
    print(part["announcement_id"], "ocr regions", len(regions), "new", len(queued), flush=True)

with connect() as db, db.transaction():
    chunk_offset = 0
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
            # 页偏移映射物理页；块 id 偏移用累计块数，避免部分间碰撞。
            for i, c in enumerate(parts):
                cid = (int(c.code) * 10000 + c.year) * 1_000_000 + chunk_offset + i
                tf = Counter(tokens(c.section + "\n" + c.text))
                copy.write_row((cid, rid, offset + c.page, c.section, c.text, digest(c.document),
                                Jsonb(tf), sum(tf.values())))
        chunk_offset += len(parts)
        print(rid, f"part {part['announcement_id']} chunks {len(parts)} chunk_offset {chunk_offset}", flush=True)
    db.execute("DELETE FROM lexicon")
    db.execute("""INSERT INTO lexicon
        WITH n AS (SELECT count(*)::float8 AS total FROM chunks),
        df AS (SELECT t, count(*) AS freq FROM chunks
               CROSS JOIN LATERAL jsonb_object_keys(terms) t GROUP BY t)
        SELECT t, greatest(1e-6, ln((total-freq+0.5)/(freq+0.5))) FROM df, n""")
print("chunks+lexicon done", flush=True)

with connect() as db:
    bailian.embed_documents(db, bailian.DEFAULT)
print("P2-OK", flush=True)
