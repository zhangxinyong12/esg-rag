"""批量下载 7 家快递公司 2020-2025 年报 PDF：巨潮 A 股 28 份 + 港交所 9 份。登记 sha256/来源。"""
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import requests

BASE = "http://www.cninfo.com.cn"
QUERY = BASE + "/new/hisAnnouncement/query"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": BASE + "/new/fulltextSearch?notautosubmit=&keyWord=",
}
OUT = Path("D:/esg-rag/data/raw/annual")
OUT.mkdir(parents=True, exist_ok=True)
REGISTRY = OUT / "annual-registry.json"
registry = json.loads(REGISTRY.read_text(encoding="utf-8")) if REGISTRY.exists() else {}

COMPANIES = {
    "002352": "顺丰控股", "600233": "圆通速递", "002468": "申通快递",
    "002120": "韵达股份", "603056": "德邦股份",
}
YEARS = (2020, 2021, 2022, 2023, 2024, 2025)

s = requests.Session()
s.headers.update(HEADERS)

failures, downloaded, skipped = [], [], []

# —— A 股（巨潮）——
for code, name in COMPANIES.items():
    r = s.post(BASE + "/new/information/topSearch/query", data={"keyWord": code, "maxNum": 10}, timeout=30)
    orgs = r.json()
    org_id = next((x["orgId"] for x in orgs if x.get("code") == code), "")
    found = {}
    r = s.post(QUERY, data={
        "pageNum": 1, "pageSize": 60, "column": "szse", "tabName": "fulltext",
        "plate": "", "stock": f"{code},{org_id}".strip(","), "searchkey": "", "secid": "",
        "category": "category_ndbg_szsh", "trade": "", "seDate": "2021-01-01~2026-12-31",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }, timeout=60)
    for ann in r.json().get("announcements") or []:
        title = re.sub("<[^>]+>", "", ann["announcementTitle"])
        if re.search(r"摘要|英文|已取消|更正后", title):
            continue
        m = re.search(r"(20\d\d)年?年度报告", title)
        if not m or re.search(r"修订|更正", title):
            continue
        year = int(m.group(1))
        if year in YEARS and (year not in found or "修订" in title):
            found[year] = dict(title=title, url="http://static.cninfo.com.cn/" + ann["adjunctUrl"],
                               announcement_id=ann["announcementId"])
    for year in YEARS:
        key = f"{code}-{year}"
        dest = OUT / f"{code}-{year}-annual.pdf"
        if key in registry and (OUT / registry[key]["file"]).exists():
            skipped.append(key)
            continue
        if year not in found:
            failures.append(dict(key=key, reason="巨潮未检索到该年度报告"))
            continue
        info = found[year]
        try:
            with s.get(info["url"], timeout=300, stream=True) as resp:
                resp.raise_for_status()
                tmp = dest.with_suffix(".partial")
                tmp.write_bytes(resp.content)
                tmp.replace(dest)
            sha = hashlib.file_digest(open(dest, "rb"), "sha256").hexdigest()
            registry[key] = dict(file=dest.name, code=code, name=name, year=year,
                                 title=info["title"], url=info["url"], announcement_id=info["announcement_id"],
                                 sha256=sha, bytes=dest.stat().st_size, source="cninfo")
            downloaded.append(key)
            print("OK", key, dest.stat().st_size // 1024, "KB", flush=True)
            REGISTRY.write_text(json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")
            time.sleep(1.5)
        except Exception as e:
            failures.append(dict(key=key, reason=f"下载异常 {type(e).__name__}: {e}"))
            print("FAIL", key, e, flush=True)

# —— 港股（披露易）——
HK = {"2057": "中通快递", "1519": "极兔速递-HK"}
HK_YEARS = {"2057": YEARS, "1519": (2023, 2024, 2025)}
for code, name in HK.items():
    r = s.get("https://www1.hkexnews.hk/search/titleSearchServlet.do", params={
        "sortDir": "0", "category": "0", "market": "SEHK", "stockId": "-1",
        "stockcode": code, "documentType": "-1", "fromDate": "20210101",
        "toDate": "20261231", "title": "年度報告", "searchType": "1", "t1code": "-2",
    }, timeout=60)
    try:
        data = json.loads(r.text)
        rows = data if isinstance(data, list) else data.get("result", [])
        rows = [json.loads(x) if isinstance(x, str) else x for x in rows]
    except Exception:
        rows = []
    found = {}
    for item in rows:
        title = re.sub("<[^>]+>", "", item.get("TITLE", ""))
        if not re.search(r"年度報告|年度报告", title) or re.search(r"摘要|英文|Summary|supplement", title, re.I):
            continue
        m = re.search(r"(20\d\d)", title)
        if not m:
            continue
        year = int(m.group(1))
        if year in HK_YEARS[code] and year not in found:
            found[year] = dict(title=title, link=item.get("FILE_LINK", ""), date=item.get("DATE_TIME", ""))
    for year in HK_YEARS[code]:
        key = f"{code}-{year}"
        dest = OUT / f"{code}-{year}-annual.pdf"
        if key in registry and (OUT / registry[key]["file"]).exists():
            skipped.append(key)
            continue
        if year not in found:
            failures.append(dict(key=key, reason="披露易未检索到该年度报告"))
            continue
        info = found[year]
        link = info["link"]
        url = "https://www1.hkexnews.hk" + link if link.startswith("/") else link
        if "concatcn" not in url and "/HK/" not in url:
            url = url.replace("/listedco/listconews/", "/listedco/concatcn/")
        try:
            with s.get(url, timeout=300, stream=True) as resp:
                resp.raise_for_status()
                tmp = dest.with_suffix(".partial")
                tmp.write_bytes(resp.content)
                tmp.replace(dest)
            sha = hashlib.file_digest(open(dest, "rb"), "sha256").hexdigest()
            registry[key] = dict(file=dest.name, code=code, name=name, year=year,
                                 title=info["title"], url=url, sha256=sha,
                                 bytes=dest.stat().st_size, source="hkexnews")
            downloaded.append(key)
            print("OK", key, dest.stat().st_size // 1024, "KB", flush=True)
            REGISTRY.write_text(json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")
            time.sleep(1.5)
        except Exception as e:
            failures.append(dict(key=key, reason=f"下载异常 {type(e).__name__}: {e}"))
            print("FAIL", key, e, flush=True)

REGISTRY.write_text(json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")
print("\n== 汇总 ==")
print("downloaded:", len(downloaded), "| skipped(已有):", len(skipped), "| failures:", len(failures))
for f in failures:
    print("FAIL:", f["key"], f["reason"])
