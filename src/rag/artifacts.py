"""不可变解析包。归档路径由原件和解析参数确定，索引版本独立于解析包。"""
import hashlib
import json
import zipfile
from datetime import datetime, timezone
from uuid import uuid4

from .corpus import CACHE

OUT = CACHE / "mineru"
CONFIG = {"model_version": "vlm", "enable_table": True, "enable_formula": True, "language": "ch"}


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def key(row):
    data = json.dumps(CONFIG, sort_keys=True) + row["sha256"]
    return hashlib.sha256(data.encode()).hexdigest()


def folder(row):
    rid = row["announcement_id"]
    if not rid.isdigit():
        raise ValueError("公告 ID 无效")
    return OUT / "archives" / rid / key(row)


def content(z):
    return json.loads(z.read(next(n for n in z.namelist() if n.endswith("_content_list.json"))))


def metadata(z, row):
    if (z.testzip() or "full.md" not in z.namelist()
            or not any(n.endswith("_content_list.json") for n in z.namelist())):
        raise ValueError("结果包缺少有效结构或 Markdown")
    layout = json.loads(z.read("layout.json"))
    pages = int(row["pages"])
    if ([x["page_idx"] for x in layout["pdf_info"]] != list(range(pages))
            or any(not 0 <= item["page_idx"] < pages for item in content(z))):
        raise ValueError("物理页码校验失败 " + row["announcement_id"])
    return {"version": layout.get("_version_name", "unknown"),
            "backend": layout.get("_backend"), "ocr": layout.get("_ocr_enable")}


def publish(path, row):
    # 原包先校验并原子落盘，最后才发布完成清单。绝不覆盖已有有效结果。
    with zipfile.ZipFile(path) as z:
        details = metadata(z, row)
    sha = checksum(path)
    dest = folder(row) / (sha + ".zip")
    dest.parent.mkdir(exist_ok=True, parents=True)
    record = dict(id=row["announcement_id"], source_sha256=row["sha256"],
                  config=CONFIG, pages=int(row["pages"]), sha256=sha, bytes=path.stat().st_size,
                  path=dest.relative_to(OUT).as_posix(), **details,
                  saved_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat())
    if path != dest:
        if dest.exists() and checksum(dest) == sha:
            path.unlink()
        else:
            if dest.exists():
                dest.replace(dest.with_suffix("." + uuid4().hex + ".corrupt"))
            path.replace(dest)
    temp = dest.with_suffix("." + uuid4().hex + ".tmp")
    temp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    temp.replace(dest.with_suffix(".json"))
    return dest, record


def find(row, repair=False):
    for path in sorted(folder(row).glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        if checksum(path) != path.stem:
            continue
        try:
            record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            if (record["sha256"] == path.stem and record["source_sha256"] == row["sha256"]
                    and record["id"] == row["announcement_id"] and record["config"] == CONFIG
                    and record["path"] == path.relative_to(OUT).as_posix()):
                return path, record
        except (ValueError, KeyError, OSError):
            pass
        if repair:
            return publish(path, row)
    return None


def verified(row):
    result = find(row)
    if not result:
        raise ValueError("缺少有效解析包 " + row["announcement_id"])
    return result
