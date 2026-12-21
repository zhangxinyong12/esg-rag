"""在采集目录之外校验并解析固定的中文报告样本。"""
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import pypdfium2 as pdf

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
CACHE = ROOT / ".rag"
MANIFEST = DATA / "rag80.csv"
YEARS = range(2022, 2026)
# 封面经逐份目视核验。固定样本，避免新下载的文件悄悄改变评测范围。
CODES = """000157 000338 000651 000977 002202 002714 300015 600019 600030 600066
600115 600233 600519 600905 601336 601398 601668 601919 688111 688981""".split()
EXCLUDE = re.compile(
    r"英文|英语|English|摘要|图解|简版|简本|概要|精华|一图|简报|说明|海外版|繁体|H股|"
    r"专题|半年|季度|公告|鉴证|审验|评级|议案|制度|解读|速览|要点|节选|简要|更正说明", re.I)
REPORT = re.compile(r"ESG|环境.{0,6}社会|社会责任|可持续发展", re.I)


def eligible(r, year):
    title = re.sub(r"\s", "", r["title"])
    return (r["is_pdf"] and r["report_period"] == str(year) and str(year) in title
            and "报告" in title and bool(REPORT.search(title)) and not EXCLUDE.search(title))


def priority(r):
    return (bool(re.search("修订|更新|更正|修正", r["title"])),
            r["disclose_date"], r["announcement_id"])


def candidates():
    with (DATA / "whitelist/000300.csv").open(encoding="utf-8-sig") as f:
        names = {r["sec_code"]: r["sec_name"] for r in csv.DictReader(f)}
    by_period = defaultdict(list)
    for path in sorted((DATA / "metadata").glob("downloads_*.json")):
        batch = int(path.stem.split("_")[-1])
        for r in json.loads(path.read_text(encoding="utf-8")).values():
            code = r["sec_code"]
            if code not in names:
                continue
            # 旧登记表里的 saved_path 可能指向其他机器，且披露年不等于报告年。
            source = DATA / "raw" / str(batch) / r["filename"]
            if source.parent != DATA / "raw" / str(batch) or not source.is_file():
                continue
            for year in YEARS:
                if eligible(r, year):
                    by_period[code, year].append((r, source))
    common = {c for c in names if all((c, y) in by_period for y in YEARS)}
    print(f"四年齐全（标题初筛）{len(common)} 家")
    if missing := set(CODES) - common:
        raise ValueError(f"样本缺少合格文件或不在白名单内 {sorted(missing)}")
    for code in CODES:
        for year in YEARS:
            yield code, names[code], year, sorted(
                by_period[code, year], key=lambda pair: priority(pair[0]), reverse=True)


def page_text(page):
    tp = page.get_textpage()
    try:
        return "\n".join(line.strip() for line in tp.get_text_bounded().splitlines()
                         if line.strip())
    finally:
        tp.close()


def read_pdf(path):
    with pdf.PdfDocument(path) as doc:
        outline = {}
        for bookmark in doc.get_toc():
            dest = bookmark.get_dest()
            title = bookmark.get_title().strip()
            if dest and 2 <= len(title) <= 32:
                outline[dest.get_index()] = title
        pages = []
        for i in range(len(doc)):
            page = doc[i]
            try:
                pages.append([outline.get(i, ""), page_text(page)])
            finally:
                page.close()
    return pages


def valid_body(pages, name, year):
    intro = re.sub(r"\s+", "", "".join(s for _, s in pages[:7]))
    body = "".join(s for _, s in pages[3:-1])
    han = len(re.findall("[一-龥]", body))
    # 同比数据也会提到上年，不能仅以出现年份为准。无可提取起止日时检查前言主年份。
    periods = re.findall(r"(20\d\d)年0?1月0?1日.{0,14}?12月31日", intro)
    years = Counter(re.findall(r"20\d\d", intro))
    matched = (str(year) in periods if periods else
               years[str(year)] >= 2 and years.most_common(1)[0][0] == str(year))
    return (len(pages) >= 12 and name in intro and matched
            and bool(REPORT.search(intro)) and "报告" in intro and "报告摘要" not in intro[:80]
            and han >= 5000 and han > len(re.findall("[A-Za-z]", body))
            and len(re.findall(r"[\u3100-\u4dff\ua000-\ud7ff\ue100-\uf8ff]", body)) < len(body) * .02
            and sum(len(re.findall("[一-龥]", s)) >= 80 for _, s in pages) >= len(pages) / 2)


def source_path(r):
    path = (ROOT / r["path"]).resolve()
    if (not path.is_relative_to((DATA / "raw").resolve())
            or path.suffix.lower() != ".pdf" or not path.is_file()):
        raise ValueError("报告原件不可用")
    return path


def validate(rows):
    if (len(rows) != 80 or {(r["code"], int(r["year"])) for r in rows}
            != {(c, y) for c in CODES for y in YEARS}):
        raise ValueError("样本须为指定 20 家 × 4 个报告年")
    for key in ("announcement_id", "path", "sha256"):
        if len({r[key] for r in rows}) != 80:
            raise ValueError(f"报告重复 {key}")


def select():
    rows = []
    for code, name, year, choices in candidates():
        for r, path in choices:
            if path.stat().st_size != r["size_bytes"]:
                continue
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            try:
                pages = read_pdf(path)
            except pdf.PdfiumError:
                continue
            if valid_body(pages, name, year):
                rows.append(dict(code=code, name=name, year=year,
                                 disclosed=int(r["disclose_date"][:4]),
                                 announcement_id=r["announcement_id"], url=r["url"],
                                 title=r["title"], path=path.relative_to(ROOT).as_posix(),
                                 pages=len(pages), sha256=digest))
                print(f"{len(rows):2d} {code} {name} {year}  {len(pages)} 页", flush=True)
                break
        else:
            raise ValueError(f"{code} {year} 正文校验失败，请复核原件")
    validate(rows)
    with MANIFEST.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def reports():
    with MANIFEST.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    validate(rows)
    return rows


if __name__ == "__main__":
    select()
