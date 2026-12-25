"""MinerU 线上 API pipeline 模式解析（对比测试用）：上传 4 个切分件 → 轮询 → 下载 markdown。
与生产 VLM 解析共用同一 API，仅 model_version=pipeline。断点续跑：批次记录持久化。
用法：python scripts/annual/api_pipeline_parse.py <submit|collect|fetch>"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.rag.mineru import api, transfer

CMP = Path("D:/esg-rag-clean/.rag/compare")
BATCHES = CMP / "pipeline-api-batches"
BATCHES.mkdir(parents=True, exist_ok=True)
OUT = CMP / "pipeline" / "api"

# 对比样本：圆通 2024（p1=200 页/p2=101 页）+ 申通 2024（p1=200 页/p2=42 页）
SAMPLES = [
    dict(aid="cmptest-yt-p1", path="D:/esg-rag/data/raw/annual/600233-2024-annual-p1.pdf", name="yt-p1"),
    dict(aid="cmptest-yt-p2", path="D:/esg-rag/data/raw/annual/600233-2024-annual-p2.pdf", name="yt-p2"),
    dict(aid="cmptest-st-p1", path="D:/esg-rag/.rag/mineru/parts/002468-2024-annual-p1.pdf", name="st-p1"),
    dict(aid="cmptest-st-p2", path="D:/esg-rag/.rag/mineru/parts/002468-2024-annual-p2.pdf", name="st-p2"),
]
# pipeline 引擎配置（与生产 VLM 版仅 model_version 不同）
CONFIG = {"model_version": "pipeline", "enable_table": True, "enable_formula": True, "language": "ch"}


def submit():
    for u in SAMPLES:
        rec = BATCHES / (u["aid"] + ".json")
        if rec.is_file():
            print(u["aid"], "已有批次记录，跳过", flush=True)
            continue
        result = api("file-urls/batch", {"files": [{"name": u["aid"] + ".pdf", "data_id": u["aid"]}], **CONFIG})
        rec.write_text(json.dumps({"batch": result["batch_id"], "ids": [u["aid"]],
                                   "submitted_at": time.time()}), encoding="utf-8")
        transfer(result["file_urls"][0], Path(u["path"]), upload=True)
        print(u["aid"], "submitted batch", result["batch_id"], flush=True)
        time.sleep(3)
    print("SUBMIT-OK", flush=True)


def collect(wait_minutes=600):
    deadline = time.time() + 60 * wait_minutes
    pending = {u["aid"]: u for u in SAMPLES}
    while pending and time.time() < deadline:
        for u in list(pending.values()):
            rec = BATCHES / (u["aid"] + ".json")
            b = json.loads(rec.read_text(encoding="utf-8"))
            data = api("extract-results/batch/" + b["batch"])
            item = next(x for x in data["extract_result"]
                        if (x.get("data_id") or Path(x["file_name"]).stem) == u["aid"])
            state = item["state"]
            if state == "done":
                zpath = OUT / (u["name"] + ".zip")
                zpath.parent.mkdir(parents=True, exist_ok=True)
                transfer(item["full_zip_url"], zpath, False)
                print(u["aid"], "done →", zpath.name, flush=True)
                del pending[u["aid"]]
            elif state == "failed":
                print(u["aid"], "FAILED:", json.dumps(item, ensure_ascii=False)[:200], flush=True)
                del pending[u["aid"]]
            else:
                print(u["aid"], state, flush=True)
            time.sleep(5)
        if pending:
            print(f"待解析 {len(pending)}，窗口 {int(deadline - time.time())}s", flush=True)
            time.sleep(120)
    print("COLLECT-OK" if not pending else f"COLLECT-INCOMPLETE: {list(pending)}", flush=True)


def fetch():
    import zipfile
    for u in SAMPLES:
        zpath = OUT / (u["name"] + ".zip")
        if not zpath.is_file():
            print(u["name"], "zip 未产出", flush=True)
            continue
        with zipfile.ZipFile(zpath) as z:
            md = next(n for n in z.namelist() if n.endswith("full.md"))
            d = OUT / u["name"]
            d.mkdir(exist_ok=True)
            z.extract(md, d)
            print(u["name"], "full.md →", d / md, flush=True)
    print("FETCH-OK", flush=True)


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "submit"
    if stage == "submit":
        submit()
    elif stage == "collect":
        collect(int(sys.argv[2]) if len(sys.argv) > 2 else 600)
    elif stage == "fetch":
        fetch()
