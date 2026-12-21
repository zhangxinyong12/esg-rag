# -*- coding: utf-8 -*-
"""
巨潮资讯网（www.cninfo.com.cn）A股上市公司 ESG 报告爬虫。

数据源：POST http://www.cninfo.com.cn/new/hisAnnouncement/query
    - searchkey 为【标题】匹配（已验证：正文常用词命中极少且全部在标题高亮）
    - column=szse 实际覆盖沪深京三市（返回结果含 SH 60xxxx / SZ 00,30 / BJ 43,83,87,92）
    - seDate 过滤的是【披露日期】（公告发布时间），即"披露年份"
关键经验（调研得出的可用请求形态，缺一可能被服务端/WAF 拒绝并返回 totalRecordNum=0）：
    1. 先 GET 检索页拿到 JSESSIONID Cookie，用同一个 Session 发送后续请求；
    2. 带 X-Requested-With: XMLHttpRequest 头；
    3. 参数按浏览器页面的顺序发送（本脚本 SEARCH_PARAMS_ORDER）。
用法：
    python src/crawler/cninfo_esg_crawler.py list   --years 2023 2024 2025
    python src/crawler/cninfo_esg_crawler.py download --year 2025 --limit 2          # 采样
    python src/crawler/cninfo_esg_crawler.py cons --index 000300                     # 更新白名单
    python src/crawler/cninfo_esg_crawler.py download --year 2025 --all --stocks data/whitelist/000300.csv
输出：
    - 列表元数据:   data/metadata/esg_announcements_<年份>.json（可提交）
    - PDF:          <out>/<披露年份>/<代码>_<公告ID>.pdf（不入库，支持断点续跑；
                    默认 data/raw/，建议用 --out 指到数据盘，如 D:/esg-rag/data/raw）
    - 下载登记:     data/metadata/downloads_<年份>.json（可提交）
    - 失败清单:     data/metadata/download_failures_<年份>.json（可提交）
    - 白名单:       data/whitelist/<指数代码>.csv（可提交）
"""

import argparse
import csv
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

# ---- 常量 ----

BASE = "http://www.cninfo.com.cn"
QUERY_URL = f"{BASE}/new/hisAnnouncement/query"
SEARCH_PAGE_URL = f"{BASE}/new/commonUrl/pageOfSearch?url=disclosure/list/search"
PDF_URL = f"{BASE}/"  # adjunctUrl 形如 finalpage/2025-04-25/122xxxxx.PDF，拼在 static 域名下
PDF_HOST = "http://static.cninfo.com.cn/"

# 中证指数官网的成分股文件（官网 JS 里引用的 OSS 地址；csindex.com.cn 主站无直链 API）
CSINDEX_CONS_URL = (
    "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/"
    "file/autofile/cons/{index}cons.xls"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# 调研覆盖的标题关键词。前 4 个为任务指定的组合，后 2 个是调研发现的常见变体
# （"环境、社会及治理/与治理"式的报告名，不含"ESG"字样）。
KEYWORDS = [
    "可持续发展报告",
    "ESG报告",
    "社会责任报告",
    "环境、社会及管治",
    "环境、社会及治理",
    "环境、社会与治理",
]

# 浏览器实际发送的参数顺序；服务端对无会话请求的参数排布敏感，保持一致最稳妥
SEARCH_PARAMS_ORDER = [
    "sortName", "sortType", "pageNum", "pageSize", "column", "tabName",
    "plate", "stock", "searchkey", "secid", "category", "trade",
    "seDate", "isHLtitle",
]

# 报告类判定（剔除 <em> 标签后）：标题含 ESG 报告短语，且不是治理文件。
# 判定式由 2023-2025 实抓数据校对得出：
#   命中短语：可持续发展/ESG/社会责任/环境、社会（容错空格缺顿号、标题截断）
#   排除噪音：委员会细则、管理制度、议事规则、培训会议、评级指标等非报告文件
REPORT_PHRASE_RE = re.compile(r"(可持续发展|ESG|社会\s*责任|环境[、\s]*\s*社会)")
REPORT_NOISE_RE = re.compile(
    r"(制度|细则|规则|办法|规定|政策|议事|委员会|成立|设立|培训|会议|考核|"
    r"评价|指标|问卷|征集|调研|意见|声明|倡议|检查|自查|整改|评级|指数|"
    r"指引|问答|指南|方案|大赛|白皮书|纲要)"
)


def is_report_title(title: str) -> bool:
    """判断公告标题是否为 ESG/社会责任报告本体（而非配套治理文件）。"""
    return bool(REPORT_PHRASE_RE.search(title)) and not bool(REPORT_NOISE_RE.search(title))


# 标题中的报告期年份（"2024年度"、"2024年"或裸"2022"），取首个匹配
PERIOD_RE = re.compile(r"(20\d{2})")

EM_TAG_RE = re.compile(r"</?em>")
WS_RE = re.compile(r"\s+")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
METADATA_DIR = PROJECT_ROOT / "data" / "metadata"


def now_iso() -> str:
    """统一 UTC 时间戳，便于重跑时对比。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_title(raw: str) -> str:
    """去掉接口返回标题里的 <em> 高亮标签和多余空白。"""
    return WS_RE.sub(" ", EM_TAG_RE.sub("", raw or "")).strip()


def build_session() -> requests.Session:
    """建立会话：先访问检索页拿 JSESSIONID，再复用同一 Session。"""
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    })
    # 检索页 Cookie 是关键词查询可用的前提之一（WAF/会话校验），失败则只告警不中断
    try:
        s.get(SEARCH_PAGE_URL, timeout=30)
    except requests.RequestException as e:
        print(f"[warn] 预热检索页失败（可能影响后续查询）: {e}", flush=True)
    return s


def query_page(session: requests.Session, params: dict, interval: float) -> dict:
    """按浏览器参数顺序发送一次查询；totalRecordNum=0 视为可疑结果重试一次。

    注意：表单必须走标准 percent-encoding（requests 对 dict 自动完成）。
    手工拼接字符串会把中文原样放进 body，服务端解析失败时会【忽略 searchkey】，
    返回全年全量公告——这比报错更具迷惑性，务必用 dict 传参。
    """
    ordered = {k: params[k] for k in SEARCH_PARAMS_ORDER if k in params}
    headers = {"Referer": SEARCH_PAGE_URL}
    for attempt in (1, 2):
        resp = session.post(QUERY_URL, data=ordered, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        # 空结果有两种可能：真没有，或触发服务端限制。首页空结果重试一次以区分。
        first_page = int(params.get("pageNum", 1)) == 1
        if not (first_page and data.get("totalRecordNum") == 0 and attempt == 1):
            return data
        print(f"    [warn] 首页返回 0 条，重试（第 {attempt} 次）", flush=True)
        time.sleep(3)
    return data


def fetch_year(session: requests.Session, year: int, interval: float) -> list[dict]:
    """按披露年份抓取全部关键词的命中公告，按公告 ID 去重后返回记录列表。"""
    merged: dict[str, dict] = {}
    # 记录每条公告被哪些关键词命中（跨关键词累积，不能在关键词循环里重置）
    title_hits: dict[str, set] = {}
    for kw in KEYWORDS:
        params = {
            "sortName": "", "sortType": "",
            "pageNum": 1, "pageSize": 30,
            "column": "szse", "tabName": "fulltext",
            "plate": "", "stock": "",
            "searchkey": kw,
            "secid": "", "category": "", "trade": "",
            "seDate": f"{year}-01-01~{year}-12-31",
            "isHLtitle": "true",
        }
        first = query_page(session, params, interval)
        total = int(first.get("totalRecordNum") or 0)
        total_pages = int(first.get("totalpages") or 0)
        # 健全性检查：searchkey 被服务端忽略时返回全年全量（30 万+），
        # 这种"假成功"必须中断，否则统计数字全是垃圾
        if total > 10000:
            raise RuntimeError(
                f"关键词「{kw}」命中 {total} 条，异常偏大——"
                "大概率是 searchkey 未被服务端识别（表单编码问题），中止抓取。"
            )
        print(f"  [{year}] 关键词「{kw}」命中 {total} 条 / {total_pages} 页", flush=True)
        # 翻页：每次请求之间统一限速（query_page 内部不 sleep，限速集中在调用侧）
        pages = [first]
        for p in range(2, total_pages + 1):
            time.sleep(interval)
            pages.append(query_page(session, {**params, "pageNum": p}, interval))

        for page in pages:
            for ann in page.get("announcements") or []:
                ann_id = ann.get("announcementId")
                if not ann_id:
                    continue
                title_hits.setdefault(ann_id, set()).add(kw)
                if ann_id in merged:
                    continue
                ts = ann.get("announcementTime")
                disclose_date = (
                    datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
                    if ts else None
                )
                title = clean_title(ann.get("announcementTitle", ""))
                merged[ann_id] = {
                    "announcement_id": ann_id,
                    "sec_code": ann.get("secCode"),
                    "sec_name": clean_title(ann.get("secName") or ""),
                    "org_id": ann.get("orgId"),
                    "title": title,
                    "disclose_date": disclose_date,
                    "disclose_year": year,
                    "report_period": (m.group(1) if (m := PERIOD_RE.search(title)) else None),
                    "adjunct_url": f"{PDF_HOST}{ann.get('adjunctUrl', '')}",
                    "adjunct_type": ann.get("adjunctType"),
                    "adjunct_size_kb": ann.get("adjunctSize"),
                    "page_column": ann.get("pageColumn"),
                }
        time.sleep(interval)

    records = []
    for rec in merged.values():
        hits = sorted(title_hits[rec["announcement_id"]])
        rec["keyword_hits"] = hits
        # 分类：报告本体（含标题截断、中英文版本）记 True；
        # 治理文件、委员会公告等噪音记 False，统计时两者都保留便于后续筛选
        rec["is_report"] = is_report_title(rec["title"])
        records.append(rec)
    records.sort(key=lambda r: (r["disclose_date"] or "", r["sec_code"] or ""))
    return records


def cmd_list(args: argparse.Namespace) -> None:
    METADATA_DIR.mkdir(parents=True, exist_ok=True)
    session = build_session()
    summary = []
    for year in args.years:
        print(f"== 抓取披露年份 {year} ==", flush=True)
        records = fetch_year(session, year, args.interval)
        out = METADATA_DIR / f"esg_announcements_{year}.json"
        payload = {
            "source": "cninfo hisAnnouncement/query（标题检索）",
            "disclose_year": year,
            "keywords": KEYWORDS,
            "fetched_at": now_iso(),
            "total_unique": len(records),
            "total_report_like": sum(1 for r in records if r["is_report"]),
            "unique_companies": len({r["sec_code"] for r in records}),
            "unique_companies_report_like": len({r["sec_code"] for r in records if r["is_report"]}),
            "records": records,
        }
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        summary.append(payload)
        print(
            f"  [{year}] 去重后 {payload['total_unique']} 条公告"
            f"（报告类 {payload['total_report_like']}），"
            f"涉及公司 {payload['unique_companies']} 家"
            f"（报告类 {payload['unique_companies_report_like']} 家）→ {out}",
            flush=True,
        )
    print("\n== 汇总（披露年份: 公告数 / 报告类公告数 / 报告类公司数）==", flush=True)
    for p in summary:
        print(
            f"  {p['disclose_year']}: {p['total_unique']} / "
            f"{p['total_report_like']} / {p['unique_companies_report_like']}",
            flush=True,
        )


def load_year_records(year: int, session: requests.Session, interval: float) -> list[dict]:
    """优先读本地列表缓存；没有就现抓（保证 download 可单独重跑）。"""
    path = METADATA_DIR / f"esg_announcements_{year}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["records"]
    records = fetch_year(session, year, interval)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"records": records}, ensure_ascii=False, indent=1), encoding="utf-8")
    return records


def inspect_pdf(data: bytes) -> dict:
    """轻量 PDF 体检：文件头 + 粗略扫描件启发式（无需重型依赖）。

    扫描件启发式：纯图片型 PDF 一般没有 /Font 对象，且大量使用 DCTDecode(JPEG)。
    这是启发式不是定论，结论记录在元数据 likely_scanned 字段。
    """
    head = data[:8]
    is_pdf = head.startswith(b"%PDF")
    font_count = data.count(b"/Font")
    image_count = data.count(b"/Image")
    dct_count = data.count(b"/DCTDecode")
    likely_scanned = is_pdf and font_count == 0 and image_count > 0
    return {
        "is_pdf": is_pdf,
        "pdf_version": head.decode("ascii", "replace").strip(),
        "font_count": font_count,
        "image_count": image_count,
        "jpeg_stream_count": dct_count,
        "likely_scanned": likely_scanned,
    }


def load_stocks(path: str | None) -> set[str] | None:
    """读股票代码白名单文件：每行一个 6 位代码，忽略空行/注释/表头等。"""
    if not path:
        return None
    codes = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        code = line.strip().split(",")[0].strip()
        if re.fullmatch(r"\d{6}", code):
            codes.add(code)
    return codes


class ThrottleSignal(Exception):
    """403/429 或返回 HTML 等疑似反爬信号，触发全局降速。"""


class DownloadPool:
    """并发下载的共享状态：全局限速 + 反爬全局降速（并发 1、间隔 3s）。

    interval 是"请求开始时刻"之间的全局最小间隔（约 1 req/s 起步量），
    而不是单线程睡眠——并发下载的实际吞吐由多个并行传输决定。
    """

    def __init__(self, workers: int, interval: float):
        self.workers = workers
        self.interval = interval
        self.lock = threading.Lock()
        self.solo_lock = threading.Lock()  # 降速后串行化
        self.throttled = False
        self.last_start = 0.0

    def acquire(self) -> bool:
        """获得一次请求的开始时机；返回是否需要独占（降速状态）。"""
        while True:
            with self.lock:
                if self.throttled:
                    interval, solo = max(self.interval, 3.0), True
                else:
                    interval, solo = self.interval, False
                wait = self.last_start + interval - time.monotonic()
                if wait <= 0:
                    self.last_start = time.monotonic()
                    return solo
            time.sleep(min(wait, 1.0))

    def trip_throttle(self, why: str) -> None:
        with self.lock:
            if not self.throttled:
                self.throttled = True
                print(f"[warn] {why}——并发降为 1、请求间隔拉长到 3s", flush=True)


def download_one(session: requests.Session, url: str, fpath: Path,
                 pool: DownloadPool) -> bytes:
    """流式下载单个 PDF，落 .part 临时文件成功后改名；失败抛异常由调用方记录。

    每份指数退避重试 3 次；403/429 或响应不是 PDF（疑似反爬页）时触发全局降速。
    """
    last_err: Exception | None = None
    for attempt in range(1, 4):
        part = fpath.with_suffix(fpath.suffix + ".part")
        try:
            solo = pool.acquire()
            if solo:
                with pool.solo_lock:
                    return _stream_to_file(session, url, part, fpath, pool)
            return _stream_to_file(session, url, part, fpath, pool)
        except ThrottleSignal as e:
            last_err = e
            pool.trip_throttle(str(e))
            print(f"    [retry {attempt}/3] {fpath.name}: {e}", flush=True)
            part.unlink(missing_ok=True)
            time.sleep(10 * attempt)
        except Exception as e:  # 单文件失败不断整个任务，重试后仍失败则记录
            last_err = e
            print(f"    [retry {attempt}/3] {fpath.name}: {e}", flush=True)
            part.unlink(missing_ok=True)
            time.sleep(5 * attempt)
    raise RuntimeError(f"重试 3 次仍失败: {last_err}") from last_err


def _stream_to_file(session: requests.Session, url: str, part: Path,
                    fpath: Path, pool: DownloadPool) -> bytes:
    with session.get(url, headers={"Referer": SEARCH_PAGE_URL},
                     stream=True, timeout=(10, 300)) as resp:
        if resp.status_code in (403, 429):
            pool.trip_throttle(f"HTTP {resp.status_code}")
            raise ThrottleSignal(f"HTTP {resp.status_code}")
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        with open(part, "wb") as f:
            first = next(resp.iter_content(chunk_size=1 << 20), b"")
            # 疑似反爬：返回 HTML 错误页而非 PDF
            if not first.startswith(b"%PDF") and (
                "html" in ctype or first[:1] == b"<"
            ):
                raise ThrottleSignal(f"响应疑似 HTML 反爬页（Content-Type={ctype}）")
            f.write(first)
            for chunk in resp.iter_content(chunk_size=1 << 20):
                if chunk:
                    f.write(chunk)
    part.rename(fpath)
    return fpath.read_bytes()


WIN_ILLEGAL_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def simplify_title(raw: str) -> str:
    """标题精简：去掉「关于发布/披露…的公告」类包装语，清洗 Windows 非法字符。"""
    t = WIN_ILLEGAL_RE.sub("", raw or "").strip()
    if t.startswith("关于"):
        t = re.sub(r"^(发布|披露|公布|出具|刊发|印发|刊登)", "", t[2:])
    t = re.sub(r"(的)?(公告|通告|通知)$", "", t).strip()
    return t or "ESG报告"


def build_filename(sec_name: str, sec_code: str, year: int, title: str) -> str:
    """新命名规则：<公司简称>_<股票代码>_<披露年份>_<标题精简>.pdf，总长≤120字符。

    公司简称缺失时退回股票代码占位（调用方同时登记 name_pending）。
    """
    pending = not (sec_name or "").strip()
    name = (sec_name or "").strip()
    name = WIN_ILLEGAL_RE.sub("", name).strip(". ") or sec_code
    base = f"{name}_{sec_code}_{year}"
    max_title = max(10, 120 - len(base) - 1 - len(".pdf"))
    title_seg = simplify_title(title)[:max_title]
    return f"{base}_{title_seg}.pdf", pending


def unique_filename(fname: str, ann_id: str, taken: set[str]) -> str:
    """重名时追加公告ID后6位，保证同年目录内唯一。"""
    if fname not in taken:
        taken.add(fname)
        return fname
    stem, ext = fname.rsplit(".", 1)
    fixed = f"{stem}_{ann_id[-6:]}.{ext}"
    while fixed in taken:  # 理论上公告ID唯一即可解冲突，防御性再兜底
        fixed = f"{stem}_{ann_id[-6:]}_{len(taken)}.{ext}"
    taken.add(fixed)
    return fixed


def resolve_out_dir(out: str) -> Path:
    """解析 PDF 存储根目录：绝对路径直接用（如 D:/esg-rag/data/raw），
    相对路径基于仓库根目录解析，保证跨平台与跨盘运行一致。"""
    p = Path(out)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def cmd_download(args: argparse.Namespace) -> None:
    session = build_session()
    records = load_year_records(args.year, session, args.interval)
    reports = [r for r in records if r["is_report"]]

    stocks = load_stocks(args.stocks)
    if stocks:
        before = len(reports)
        reports = [r for r in reports if r["sec_code"] in stocks]
        print(f"白名单 {len(stocks)} 只，{args.year} 年报告命中 {len(reports)} 份"
              f"（全市场 {before} 份）", flush=True)

    if args.all:
        picked = [r for r in reports if r["adjunct_type"] == "PDF"]
    else:
        # 采样模式：按披露时间从近到远，选不同公司的前 limit 份（确定性，可重跑）
        picked, seen_codes = [], set()
        for r in reports:
            if r["sec_code"] and r["sec_code"] not in seen_codes and (
                r["adjunct_type"] == "PDF"
            ):
                picked.append(r)
                seen_codes.add(r["sec_code"])
                if len(picked) >= args.limit:
                    break

    out_dir = resolve_out_dir(args.out) / str(args.year)
    out_dir.mkdir(parents=True, exist_ok=True)
    registry_path = METADATA_DIR / f"downloads_{args.year}.json"
    failures_path = METADATA_DIR / f"download_failures_{args.year}.json"
    # 登记表以 announcement_id 为键，天然保存 公告ID ↔ 文件名 的回溯映射
    registry = (json.loads(registry_path.read_text(encoding="utf-8"))
                if registry_path.exists() else {})
    failures = (json.loads(failures_path.read_text(encoding="utf-8"))
                if failures_path.exists() else {})
    # 已占用文件名集合：磁盘现有文件 + 登记表记录，用于重名加后缀
    taken_names = {p.name for p in out_dir.glob("*.pdf")}
    taken_names |= {e["filename"] for e in registry.values() if "filename" in e}

    mode = "全量" if args.all else f"样本 {args.limit} 份"
    print(f"== 下载披露年份 {args.year}（{mode}，并发 {args.workers}），"
          f"待下载 {len(picked)} 份 ==", flush=True)

    # 文件名分配与去重检查都在主线程串行完成，登记表只在主线程写入，
    # 并发只发生在纯下载环节，天然避免并发写坏 JSON
    tasks = []  # (record, fname, fpath, needs_download)
    for r in picked:
        ann_id = r["announcement_id"]
        entry = registry.get(ann_id)
        if entry and "filename" in entry:
            fname, name_pending = entry["filename"], entry.get("name_pending", False)
        else:
            fname, name_pending = build_filename(
                r["sec_name"], r["sec_code"], args.year, r["title"])
            fname = unique_filename(fname, ann_id, taken_names)
        fpath = out_dir / fname
        tasks.append((r, fname, fpath,
                      not (fpath.exists() and fpath.stat().st_size > 0)))

    pool = DownloadPool(args.workers, args.interval)
    counters = {"ok": 0, "skip": 0, "fail": 0}
    done = 0

    def save_registry():
        registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")

    def record_entry(r, fname, fpath, check):
        registry[r["announcement_id"]] = {
            "announcement_id": r["announcement_id"],
            "filename": fname,
            "name_pending": registry.get(r["announcement_id"], {}).get("name_pending",
                not (r["sec_name"] or "").strip()),
            "sec_code": r["sec_code"],
            "sec_name": r["sec_name"],
            "title": r["title"],
            "report_period": r["report_period"],
            "disclose_date": r["disclose_date"],
            "url": r["adjunct_url"],
            "saved_path": fpath.resolve().as_posix(),
            "size_bytes": fpath.stat().st_size,
            "downloaded_at": registry.get(r["announcement_id"], {}).get("downloaded_at",
                now_iso()),
            **check,
        }

    # 先登记无需下载的（已存在），其余交给并发 worker
    pending_tasks = []
    for r, fname, fpath, needs in tasks:
        if needs:
            pending_tasks.append((r, fname, fpath))
        else:
            counters["skip"] += 1
            done += 1
            record_entry(r, fname, fpath, inspect_pdf(fpath.read_bytes()))

    def work(item):
        r, fname, fpath = item
        try:
            download_one(session, r["adjunct_url"], fpath, pool)
            return item, None
        except Exception as e:
            return item, e

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = [ex.submit(work, t) for t in pending_tasks]
        for fut in as_completed(futures):
            (r, fname, fpath), err = fut.result()
            done += 1
            if err is not None:
                counters["fail"] += 1
                failures[r["announcement_id"]] = {
                    "announcement_id": r["announcement_id"],
                    "filename": fname,
                    "sec_code": r["sec_code"], "sec_name": r["sec_name"],
                    "title": r["title"], "url": r["adjunct_url"],
                    "error": str(err), "failed_at": now_iso(),
                }
                failures_path.write_text(
                    json.dumps(failures, ensure_ascii=False, indent=1),
                    encoding="utf-8")
            else:
                counters["ok"] += 1
                record_entry(r, fname, fpath, inspect_pdf(fpath.read_bytes()))
            if done % 10 == 0 or done == len(tasks):
                # 长任务进度：定期落盘元数据，中断后已下载部分也有记录
                save_registry()
                total_mb = sum(e["size_bytes"] for e in registry.values()) / 1e6
                print(f"  进度 {done}/{len(tasks)} ok={counters['ok']} "
                      f"skip={counters['skip']} fail={counters['fail']} "
                      f"累计 {total_mb:.0f}MB", flush=True)

    registry_path.write_text(
        json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")
    # 失败清单无失败也写空文件，保证打印出来的路径真实存在
    failures_path.write_text(
        json.dumps(failures, ensure_ascii=False, indent=1), encoding="utf-8")
    total_mb = sum(e["size_bytes"] for e in registry.values()) / 1e6
    scanned = sum(1 for e in registry.values() if e.get("likely_scanned"))
    print(f"完成：新增 {ok} 跳过 {skip} 失败 {fail}；登记 {len(registry)} 份 "
          f"共 {total_mb:.0f}MB，疑似扫描件 {scanned} 份", flush=True)
    print(f"元数据 → {registry_path}；失败清单 → {failures_path}", flush=True)


def cmd_cons(args: argparse.Namespace) -> None:
    """从中证指数官网拉取指数成分名单，落白名单 txt + 元信息 JSON。

    xlrd 仅在此命令需要（解析官网的 .xls，轻量纯 Python 库）；
    list/download 两个命令保持只依赖 requests。
    """
    try:
        import xlrd  # 延迟导入：不用 cons 命令就不需要安装
    except ImportError:
        sys.exit("cons 命令需要 xlrd：pip install xlrd")

    url = CSINDEX_CONS_URL.format(index=args.index)
    resp = requests.get(url, headers={
        "User-Agent": USER_AGENT,
        "Referer": "https://www.csindex.com.cn/",
    }, timeout=60)
    resp.raise_for_status()
    if not resp.content.startswith(b"\xd0\xcf\x11\xe0"):
        sys.exit(f"下载内容不是合法的 xls（HTTP {resp.status_code}，"
                 f"{len(resp.content)}B），官网文件地址可能已变更")

    METADATA_DIR.mkdir(parents=True, exist_ok=True)
    xls_path = METADATA_DIR / f"{args.index}cons.xls"
    xls_path.write_bytes(resp.content)

    book = xlrd.open_workbook(file_contents=resp.content)
    sheet = book.sheet_by_index(0)
    # 表头行里定位"成份券代码"列（兼容中英混排表头，找不到就退回第 5 列）
    code_col = next(
        (c for c in range(sheet.ncols)
         if "成份券代码" in str(sheet.cell_value(0, c))
         or "Constituent Code" in str(sheet.cell_value(0, c))),
        4,
    )
    codes, names, trade_date, index_name = [], {}, None, None
    for r in range(1, sheet.nrows):
        row = [sheet.cell_value(r, c) for c in range(sheet.ncols)]
        code = str(row[code_col]).strip()
        if re.fullmatch(r"\d{6}", code):
            codes.append(code)
            names[code] = str(row[code_col + 1]).strip()
            trade_date = trade_date or str(row[0]).strip()
            index_name = index_name or str(row[2]).strip()

    # 白名单以 CSV 形式入库（代码,简称），可直接传给 download --stocks
    whitelist_dir = METADATA_DIR.parent / "whitelist"
    whitelist_dir.mkdir(parents=True, exist_ok=True)
    csv_path = whitelist_dir / f"{args.index}.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["sec_code", "sec_name"])
        for c in codes:
            writer.writerow([c, names[c]])

    txt_path = METADATA_DIR / f"{args.index}_stocks.txt"
    txt_path.write_text("\n".join(codes) + "\n", encoding="utf-8")
    meta = {
        "index_code": args.index,
        "index_name": index_name,
        "trade_date": trade_date,
        "constituent_count": len(codes),
        "source_url": url,
        "fetched_at": now_iso(),
        "constituents": [
            {"sec_code": c, "sec_name": names[c]} for c in codes
        ],
    }
    json_path = METADATA_DIR / f"{args.index}_stocks.json"
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"指数 {args.index}（{index_name}）成分股 {len(codes)} 只，"
          f"交易日 {trade_date} → {csv_path.name} / {json_path.name}", flush=True)


def main() -> None:
    # Windows 控制台默认编码可能不是 UTF-8，强制输出流用 UTF-8 避免打印中文报错
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="cninfo_esg_crawler",
        description="巨潮资讯网 A股上市公司 ESG 报告爬虫",
        epilog="示例：download --year 2025 --all --stocks data/whitelist/000300.csv",
    )
    # 限速参数挂到公共父解析器上，两个子命令共享；默认 1.0s ≈ 1 req/s
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--interval", type=float, default=1.0,
                        help="请求间隔秒数，默认 1.0（约 1 req/s）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", parents=[common], help="按披露年份抓取公告列表并落元数据")
    p_list.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025],
                        help="披露年份，默认 2023 2024 2025")
    p_list.set_defaults(func=cmd_list)

    p_dl = sub.add_parser("download", parents=[common], help="下载 PDF（采样或白名单全量）")
    p_dl.add_argument("--year", type=int, required=True, help="披露年份")
    p_dl.add_argument("--limit", type=int, default=3, help="采样模式的份数，默认 3")
    p_dl.add_argument("--all", action="store_true",
                      help="全量模式：下载该年全部报告类 PDF（配合 --stocks 做白名单过滤）")
    p_dl.add_argument("--stocks", help="股票代码白名单文件路径（CSV 或每行一个 6 位代码）")
    p_dl.add_argument("--out", default="data/raw",
                      help="PDF 存储根目录（默认 data/raw；大文件建议指向数据盘，如 --out D:/esg-rag/data/raw）")
    p_dl.add_argument("--workers", type=int, default=2,
                      help="并发下载线程数，默认 2（调大提速但更消耗带宽，遇反爬会自动降为 1）")
    p_dl.set_defaults(func=cmd_download)

    p_cons = sub.add_parser("cons", help="从中证指数官网拉取指数成分股名单（白名单）")
    p_cons.add_argument("--index", default="000300", help="指数代码，默认 000300（沪深300）")
    p_cons.set_defaults(func=cmd_cons)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
