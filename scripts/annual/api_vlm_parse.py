"""申通 2024 VLM 重解析（错配修复）：本地切分件 → API vlm → publish 到本地 archives →
scp 到服务器同路径，服务器管线 find 命中后自动 build 入库。
用法：python scripts/annual/api_vlm_parse.py <submit|collect|fetch>"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.rag.artifacts import CONFIG, publish
from src.rag.mineru import api, transfer

CMP = Path("D:/esg-rag-clean/.rag/compare")
BATCHES = CMP / "vlm-stfix-batches"
BATCHES.mkdir(parents=True, exist_ok=True)
ZIPS = CMP / "vlm-stfix"
ZIPS.mkdir(parents=True, exist_ok=True)

# 切分件：p1=200 页/p2=42 页（sha 99dd32fd/be6874ab），announcement_id 与生产 archives 对齐
PARTS = [
    dict(aid="stfix-vlm-p1", archive_dir="12233192011", report_id="1223319201", code="002468",
         name="申通快递", year=2024, offset=0, pages=200,
         path="D:/esg-rag/.rag/mineru/parts/002468-2024-annual-p1.pdf",
         sha256="99dd32fd6c361bb97a2c85239f9b1b37291701c91f6f351695791369689e4025",
         title="申通快递 2024 年年度报告", url="", disclosed=2025),
    dict(aid="stfix-vlm-p2", archive_dir="12233192012", report_id="1223319201", code="002468",
         name="申通快递", year=2024, offset=200, pages=42,
         path="D:/esg-rag/.rag/mineru/parts/002468-2024-annual-p2.pdf",
         sha256="be6874ab4733cd78c67d1e252813062292607484ef6477805944702463027421",
         title="申通快递 2024 年年度报告", url="", disclosed=2025),
]


def submit():
    for u in PARTS:
        rec = BATCHES / (u["aid"] + ".json")
        if rec.is_file():
            print(u["aid"], "已有批次记录，跳过", flush=True)
            continue
        result = api("file-urls/batch", {"files": [{"name": u["aid"] + ".pdf",
                    "data_id": u["aid"]}], **CONFIG})
        rec.write_text(json.dumps({"batch": result["batch_id"], "ids": [u["aid"]],
                                   "submitted_at": time.time()}), encoding="utf-8")
        transfer(result["file_urls"][0], Path(u["path"]), upload=True)
        print(u["aid"], "submitted", result["batch_id"], flush=True)
        time.sleep(3)
    print("SUBMIT-OK", flush=True)


def collect(wait_minutes=600):
    deadline = time.time() + 60 * wait_minutes
    pending = {u["aid"]: u for u in PARTS}
    while pending and time.time() < deadline:
        for u in list(pending.values()):
            b = json.loads((BATCHES / (u["aid"] + ".json"))
                           .read_text(encoding="utf-8"))
            data = api("extract-results/batch/" + b["batch"])
            item = next(x for x in data["extract_result"] if x.get("data_id") == u["aid"])
            state = item["state"]
            if state == "done":
                tmp = ZIPS / (u["aid"] + ".download")
                transfer(item["full_zip_url"], tmp, False)
                publish(tmp, dict(u, announcement_id=u["archive_dir"]))
                print(u["aid"], "published", flush=True)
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
    print("COLLECT-OK" if not pending else f"COLLECT-INCOMPLETE", flush=True)


def fetch():
    """列出 publish 后的本地 archives 产物路径，供 scp 到服务器同路径。"""
    for u in PARTS:
        import glob
        for j in glob.glob(f"D:/esg-rag/.rag/mineru/archives/{u['archive_dir']}/*/*.json"):
            print("local archive:", j)


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "submit"
    {"submit": submit, "collect": collect, "fetch": fetch}[stage]()
