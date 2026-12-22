"""以物理页为硬边界，保留原文行序。中文双字词频与页码在同一事务落库。"""
import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from .corpus import read_pdf, reports, source_path, valid_body
from .database import INDEX, connect

HAN = re.compile("[一-龥]")
TABLE = re.compile(r"(?:指标|名称|项目|类别|单位|维度).{0,35}(?:单位|20\d\d|要求|措施)|20\d\d\s*年?\s+20\d\d")
HEADING = re.compile(r"^(?:案例|专题|第.{1,4}[章节]|[一二三四五六七八九十]+、|\d+\.\d+)|"
                     r"(?:管理|安全|治理|保护|机制|责任|发展|转型|行动|体系|培训|创新|目标|战略|实践)$")


def compact(text):
    return re.sub(r"\s+", "", text)


def normalize(text):
    # 有的 PDF 用部首字形表示普通汉字，例如宇通客车 2024 年报中的“⻋”。
    text = re.sub("[⼀-⿕]", lambda m: unicodedata.normalize("NFKC", m[0]), text)
    return text.translate(str.maketrans("⺟⺠⻅⻆⻋⻓⻔⻘⻛⻝⻢⻣⻮⻰", "母民见角车长门青风食马骨齿龙"))


def tokens(text):
    for word in re.findall(r"[一-龥]+|[a-z]+|\d+", compact(text).lower()):
        if HAN.match(word):
            for i in range(len(word) - 1):
                yield word[i:i+2]
        else:
            yield word


def header_key(line):
    return re.sub(r"\d+", "#", compact(line))


def clean_pages(pages):
    # 只在页缘识别高频导航栏，正文中的同名小标题和表格行仍保留。
    lines = []
    for _, text in pages:
        text = re.sub(r"[\x00-\x08]", "", normalize(text))
        # 个别页缺失正确字体映射。拒绝乱码段，保留原 PDF 物理页编号。
        if len(re.findall(r"[\u0400-\u1dff\u3100-\u4dff\ua000-\ud7ff\ue100-\uf8ff�]", text)) > len(text)*.04:
            text = ""
        lines.append(text.splitlines())
    repeated = Counter(k for page in lines for k in
                       {header_key(s) for s in page[:14] + page[-10:] if HAN.search(s)})
    for page in lines:
        yield [s for i, s in enumerate(page)
               if not ((i < 14 or i >= len(page)-10)
                       and repeated[header_key(s)] >= max(5, len(pages) / 4))
               and not ((i < 2 or i >= len(page)-2) and re.fullmatch(r"[-\d\s]{1,9}", s))]


def split(lines, limit=850):
    # 短段重叠，尽量在句末换块。跨块的同页表格额外携带最近的表头。
    start = 0
    lines = [s[i:i+limit] for s in lines for i in range(0, len(s), limit)]
    while start < len(lines):
        end, size, boundary = start, 0, None
        while end < len(lines) and size + len(lines[end]) <= limit:
            size += len(lines[end])
            end += 1
            if size >= limit * 0.65 and lines[end-1].endswith(("。", "；", "！")):
                boundary = end
        if end < len(lines) and boundary:
            end = boundary
        part = lines[start:end]
        if start and any(re.search(r"\d", s) for s in part[:3]):
            head = next((s for s in reversed(lines[:start]) if len(s) < 80 and TABLE.search(s)), None)
            if head:
                part = [head] + part
        yield part
        if end == len(lines):
            break
        first = start
        start = end
        overlap = 0
        while start > max(first+1, end-3) and overlap + len(lines[start-1]) <= 80:
            overlap += len(lines[start-1])
            start -= 1


def section(lines, outline):
    for s in lines:
        if 3 <= len(s) <= 32 and HAN.search(s) and HEADING.search(s) and not re.search("[。；]", s):
            return s
    if outline:
        return outline
    return next((s for s in lines[:3] if re.fullmatch(r"[一-龥A-Za-z]{4,14}", s)), "正文")


@dataclass(frozen=True)
class Chunk:
    code: str
    name: str
    year: int
    page: int
    section: str
    text: str
    parent: int | None = None
    # 检索分数透传（全过程面板用）：某一路无命中时该分量为 None。
    scores: dict | None = None

    @property
    def key(self):
        return f"{self.code}-{self.year}-{self.page}"

    @property
    def document(self):
        return f"{self.name} {self.year}年 {self.section}\n{self.text}"


def chunks(report, pages):
    outline = ""
    for i, lines in enumerate(clean_pages(pages)):
        outline = pages[i][0] or outline
        for part in split(lines):
            text = "\n".join(part)
            if len(HAN.findall(text)) >= 20:
                yield Chunk(report["code"], report["name"], int(report["year"]), i+1,
                            section(part, outline), text)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def import_report(db, r, rechunk=False):
    path = source_path(r)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != r["sha256"]:
            raise ValueError(f"原件已变更，请复核公告 {r['announcement_id']}")
    rid = r["announcement_id"]
    existing = db.execute("SELECT sha256 FROM reports WHERE id=%s", (rid,)).fetchone()
    if existing and existing[0] != r["sha256"]:
        raise ValueError(f"同一公告 ID 内容冲突 {rid}")
    if existing and not rechunk:
        if INDEX == "mineru":
            from .artifacts import verified
            from .structured import VERSION
            _, record = verified(r)
            if db.execute("SELECT checksum,version FROM artifacts WHERE report_id=%s",
                          (rid,)).fetchone() != (record["sha256"], VERSION):
                raise ValueError(f"分块或归档已更新，请在待验收索引中使用 --rechunk {rid}")
        return 0
    if INDEX == "mineru":
        from .structured import VERSION, parse
        pages, parts, record = parse(r)
    else:
        pages = read_pdf(path)
        if not valid_body(pages, r["name"], r["year"]):
            raise ValueError(f"PDF 正文不匹配 {rid}")
        parts = list(chunks(r, pages))
    if len(pages) != int(r["pages"]):
        raise ValueError(f"PDF 页数不匹配 {rid}")
    if not parts:
        raise ValueError(f"无可索引正文 {rid}")
    if existing:
        # 仅重建派生内容，保留引用记录、原件和管理状态。未变的向量仍按摘要命中。
        db.execute("UPDATE artifacts SET checksum=%s,version=%s,path=%s WHERE report_id=%s",
                   (record["sha256"], VERSION, record["path"], rid))
        old = db.execute("SELECT fingerprint FROM chunks WHERE report_id=%s ORDER BY id",
                         (rid,)).fetchall()
        if old == [(digest(c.document),) for c in parts]:
            return 0
        db.execute("DELETE FROM chunks WHERE report_id=%s", (rid,))
        with db.cursor() as cur:
            cur.executemany("UPDATE pages SET outline=%s,body=%s WHERE report_id=%s AND page=%s",
                            [(title, text, rid, i) for i, (title, text) in enumerate(pages, 1)])
    else:
        db.execute("""INSERT INTO reports(id,code,name,year,disclosed,title,url,path,sha256,pages)
            VALUES (%(announcement_id)s,%(code)s,%(name)s,%(year)s,%(disclosed)s,%(title)s,
            %(url)s,%(path)s,%(sha256)s,%(pages)s)""", r)
        other = "rag" if INDEX == "mineru" else "mineru"
        db.execute(f"""UPDATE reports r SET enabled=prev.enabled FROM {other}.reports prev
                       WHERE r.id=prev.id AND r.id=%s""", (rid,))
        if INDEX == "mineru":
            db.execute("INSERT INTO artifacts VALUES (%s,%s,%s,%s)",
                       (rid, record["sha256"], VERSION, record["path"]))
        with db.cursor().copy("COPY pages FROM STDIN") as copy:
            for i, (outline, body) in enumerate(pages, 1):
                copy.write_row((rid, i, outline, body.replace("\0", "")))
    with db.cursor().copy("COPY chunks FROM STDIN") as copy:
        for i, c in enumerate(parts):
            # 先按代码和年份，再按文档内顺序打破同分，不受分批入库顺序影响。
            cid = (int(c.code)*10000 + c.year)*1_000_000 + i
            tf = Counter(tokens(c.section + "\n" + c.text))
            copy.write_row((cid, rid, c.page, c.section, c.text, digest(c.document),
                            Jsonb(tf), sum(tf.values())))
    return len(parts)


def build(code=None, year=None, ready_only=False, rechunk=False):
    if rechunk and INDEX != 'mineru':
        raise ValueError('--rechunk 仅用于 MinerU 派生索引')
    selected = [r for r in reports() if (not code or code == r["code"])
                and (not year or year == int(r["year"]))]
    if ready_only and INDEX != "family":
        if INDEX != "mineru":
            raise ValueError("--ready-only 仅供增量导入已归档的 MinerU 报告")
        from .artifacts import find
        from .ocr import output
        selected = [r for r in selected if (source := find(r)) and output(source[1]).is_file()]
    if not selected:
        raise ValueError("清单未命中")
    with connect() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(284502)")
        count = 0
        if INDEX == "family":
            from .family import build_family
            count = build_family(db, code, year, ready_only)
            selected = db.execute("SELECT id FROM reports").fetchall()
        else:
            for r in selected:
                count += import_report(db, r, rechunk)
                print(r["name"], r["year"], "已核对", flush=True)
        if count:
            # 全局文档频率保持同一统计口径。停用报告在候选选择时排除。
            db.execute("DELETE FROM lexicon")
            db.execute("""INSERT INTO lexicon
                WITH n AS (SELECT count(*)::float8 AS total FROM chunks),
                df AS (SELECT t, count(*) AS freq FROM chunks
                       CROSS JOIN LATERAL jsonb_object_keys(terms) t GROUP BY t)
                SELECT t, greatest(1e-6, ln((total-freq+0.5)/(freq+0.5))) FROM df,n""")
        print(f"核对 {len(selected)} 份，写入 {count} 块")
