"""结构化片段 → 同报告同节父块 → 物理页内子块。"""
import json
import re
from collections import Counter
from pathlib import Path

from psycopg.types.json import Jsonb

from .index import Chunk, digest, tokens

PROTOCOL = json.loads(Path(__file__).with_name("protocol.json").read_text(encoding="utf-8"))
B = PROTOCOL["variants"]["B"]


def children(text):
    # 表格切开时重复图题、表头与单位，正文重叠则取前段末尾 60 字。
    lines = text.splitlines()
    limit = B["child_chars"]
    start = next((i for i, line in enumerate(lines) if " | " in line), -1)
    if start >= 0 and len(text) > limit:
        end = start+1
        if end < len(lines) and re.search(r"单位|20\d\d.{1,10}20\d\d", lines[end]):
            end += 1
        prefix = "\n".join(lines[:end]) + "\n"
        if len(prefix) < limit//2 and end < len(lines):
            block = prefix
            for line in lines[end:]:
                if len(block)+len(line)+1 > limit and block != prefix:
                    yield block.rstrip()
                    block = prefix
                while len(prefix)+len(line) > limit:
                    yield prefix + line[:limit-len(prefix)]
                    line = line[limit-len(prefix):]
                block += line + "\n"
            if block != prefix:
                yield block.rstrip()
            return
    start = 0
    while start < len(text):
        end = start+limit
        if end >= len(text):
            yield text[start:]
            break
        at = max(text.rfind(mark, start+300, end) for mark in "。！？；\n")
        if at >= 0:
            end = at+1
        yield text[start:end]
        start = end-B["overlap_chars"]


def parents(passages):
    current, section, size = [], None, 0
    for page, title, body in passages:
        if current and (section != title or size >= B["parent_chars"]
                        or size+len(body)+1 > B["parent_max"]):
            yield section, current
            current, size = [], 0
        section = title
        if current and current[-1][0] == page:
            current[-1][1] += "\n" + body
        else:
            current.append([page, body])
        size += len(body)+1
    if current:
        yield section, current


def sections(db, rid):
    # 某些短小标题在 A 中与上节同块。组父块前再次沿原页标题边界拆分。
    rows = db.execute("""SELECT c.page,c.section,c.body,p.outline FROM mineru.chunks c
          JOIN mineru.pages p USING(report_id,page) WHERE c.report_id=%s ORDER BY c.id""", (rid,))
    for page, title, body, outline in rows:
        if " | " in body or title.endswith("图片文字 OCR"):
            yield page, title, body
            continue
        headings = {s.split(" / ")[-1]: s for s in outline.splitlines()}
        buf = []
        for line in body.splitlines():
            if line in headings and headings[line] != title:
                if buf:
                    yield page, title, "\n".join(buf)
                title, buf = headings[line], []
            buf.append(line)
        if buf:
            yield page, title, "\n".join(buf)


def build_family(db, code, year, ready_only):
    rows = db.execute("""SELECT r.id,r.code,r.name,r.year,a.checksum,a.version FROM mineru.reports r
            JOIN mineru.artifacts a ON a.report_id=r.id ORDER BY r.code,r.year""").fetchall()
    if not rows or (not ready_only and len(rows) != 80):
        raise ValueError("请先完成结构化索引，增量实验可用 --ready-only")
    total = 0
    for rid, c, name, y, sha, version in rows:
        if (code and c != code) or (year and year != y):
            continue
        key = (sha, version, B["version"])
        old = db.execute("SELECT checksum,source_version,version FROM artifacts WHERE report_id=%s",
                         (rid,)).fetchone()
        if old == key:
            continue
        if version != PROTOCOL["variants"]["A"]["version"]:
            raise ValueError("结构化切片与协议版本不一致")
        if old:
            db.execute("DELETE FROM artifacts WHERE report_id=%s", (rid,))
        db.execute("INSERT INTO artifacts VALUES (%s,%s,%s,%s)", (rid, *key))
        base = (int(c)*10000 + y)*1_000_000
        groups, parts = [], []
        for i, (title, passages) in enumerate(parents(sections(db, rid))):
            groups.append((base+i, rid, title, Jsonb(passages)))
            for page, body in passages:
                for text in children(body):
                    if text.strip():
                        part = Chunk(c, name, y, page, title, text)
                        tf = Counter(tokens(title + "\n" + text))
                        parts.append((base+len(parts), rid, page, title, text, digest(part.document),
                                      Jsonb(tf), sum(tf.values()), base+i))
        for cmd, batch in [("COPY parents FROM STDIN", groups), ("COPY chunks FROM STDIN", parts)]:
            with db.cursor().copy(cmd) as copy:
                for row in batch:
                    copy.write_row(row)
        print(name, y, "父块", len(groups), "子块", len(parts))
        total += len(parts)
    return total
