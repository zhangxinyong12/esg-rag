"""按 MinerU 的物理页、标题、段落和表格组织证据，读归档不访问解析服务。"""
import html
import json
import re
import zipfile
from collections import defaultdict
from html.parser import HTMLParser

from .artifacts import content, verified
from .index import Chunk, HAN, normalize
from .ocr import output, texts

VERSION = "mineru-bailian-v2"
LIMIT = 820


class Grid(HTMLParser):
    """合并单元格展开到占据的行和列，避免单位和指标错位。"""
    def __init__(self):
        super().__init__()
        self.rows = defaultdict(dict)
        self.row = -1
        self.cell = None
        self.headers = 1

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row += 1
            self.col = 0
        elif tag in ("td", "th") and self.row >= 0:
            self.cell = []
            attrs = dict(attrs)
            self.height, self.width = [
                max(1, min(200, int(v))) if v and v.isdigit() else 1
                for v in (attrs.get("rowspan"), attrs.get("colspan"))]
            if self.row == 0:
                self.headers = max(self.headers, min(self.height, 4))
            if tag == "th":
                self.headers = max(self.headers, self.row+1)
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag not in ("th", "td") or self.cell is None:
            return
        while self.col in self.rows[self.row]:
            self.col += 1
        value = " ".join("".join(self.cell).split())
        for y in range(self.row, self.row+self.height):
            for x in range(self.col, self.col+self.width):
                self.rows[y][x] = value
        self.col += self.width
        self.cell = None

    def lines(self):
        for n in range(self.row+1):
            line = self.rows[n]
            if any(line.values()):
                yield " | ".join(line.get(i, "") for i in range(max(line)+1))


def clean(text):
    return normalize(html.unescape(re.sub(r"</?(?:sup|sub|b|i|span)[^>]*>", "", text))).strip().replace("\0", "")


def table_parts(markup, caption, limit=LIMIT):
    grid = Grid()
    grid.feed(markup)
    rows = list(grid.lines())
    head = [*caption, *rows[:grid.headers]]
    if not rows:
        return
    block = head.copy()
    # 优先按完整行断开。超长单元格在下游按句切分，原 HTML 与格位仍在归档内。
    for row in rows[grid.headers:]:
        if len(block) > len(head) and len("\n".join(block))+len(row) > limit:
            yield "\n".join(block)
            block = head.copy()
        block.append(row)
    yield "\n".join(block)


def sentences(text):
    while len(text) > LIMIT:
        last = max(text.rfind(mark, LIMIT//2, LIMIT) for mark in "。！？；\n")
        cut = last+1 if last > 0 else LIMIT
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


def physical_pages(layout, entries):
    # MinerU 会把跨页段落的后半段附到前页。按原始 span 标志拆回物理页，
    # 否则段尾会被引用到错误页，尤其是仅有续段的末页。
    for idx, page in enumerate(layout):
        carry = []
        for block in page.get("para_blocks", []):
            tail = "".join(span.get("content", "") for line in block.get("lines", [])
                           for span in line["spans"] if span.get("cross_page"))
            suffix = "".join(tail.split())
            if not suffix:
                continue
            for item in reversed(entries[idx]):
                text = item.get("text", "")
                chars = list(re.finditer(r"\S", text))
                if "".join(text.split()).endswith(suffix) and idx+1 < len(layout):
                    cut = chars[-len(suffix)].start()
                    item["text"] = text[:cut].rstrip()
                    carry.append({"type": "text", "text": text[cut:], "page_idx": idx+1})
                    break
            else:
                # OCR 缺字（空缓存占位）或文本差异导致定位不到拆分点：保留原状不拆页，
                # 该段尾页码近似为前页，缺字由后续补识兜底。
                print(f"跨页段落未拆分 p{idx+1}: {suffix[:40]}", flush=True)
        if carry:
            entries[idx+1][:0] = carry


def parse(row):
    path, record = verified(row)
    sidecar = output(record)
    if not sidecar.is_file():
        raise ValueError("请先离线运行 ocr 作业 " + row["announcement_id"])
    ocr = texts(record)
    entries = defaultdict(list)
    with zipfile.ZipFile(path) as archive:
        for item in content(archive):
            entries[item["page_idx"]].append(item)
        layout = json.loads(archive.read("layout.json"))["pdf_info"]

    physical_pages(layout, entries)
    pages, parts, titles = [], [], {}
    for index, page in enumerate(layout):
        # 跨页长表在 content_list 里可能合并回第一页，取合并前的同页 HTML。
        original = {}
        for block in page["preproc_blocks"]:
            if block["type"] == "table":
                for child in block["blocks"]:
                    for line in child.get("lines", []):
                        for span in line["spans"]:
                            if span.get("image_path") and span.get("html"):
                                original["images/" + span["image_path"]] = span["html"]
        sections, segments, supplements = [], [], []
        for item in entries[index]:
            kind = item["type"]
            if kind in ("header", "page_number"):
                continue
            text = clean(item.get("text", ""))
            if level := item.get("text_level"):
                if text:
                    titles = {k: v for k, v in titles.items() if k < level}
                    titles[level] = text[:90]
            title = " / ".join(titles.values()) or "正文"
            if title not in sections:
                sections.append(title)
            name = item.get("img_path")
            caption = [clean(x) for x in item.get(kind+"_caption", []) if x]
            if kind == "table":
                markup = original.pop(name, None) or item.get("table_body", "")
                for table in table_parts(markup, caption):
                    segments.append((title, clean(table), True))
            elif kind in ("image", "chart"):
                if caption:
                    segments.append((title, "\n".join(caption), False))
                recognized = item.get("content") or ocr.get(name)
                if isinstance(recognized, str) and recognized:
                    supplements.append((title+" / 图片文字 OCR", "\n".join([*caption, clean(recognized)]), True))
            elif kind == "list":
                segments.extend((title, clean(s), False) for s in item.get("list_items", []) if isinstance(s, str))
            elif text:
                segments.append((title, text, False))
            for note in item.get(kind+"_footnote", []):
                segments.append((title, clean(note), False))
        for markup in original.values():
            for table in table_parts(markup, []):
                segments.append((" / ".join(titles.values()) or "表格", clean(table), True))
        segments.extend(supplements)
        pages.append(("\n".join(sections), "\n".join(s for _, s, _ in segments)))
        pending, heading = [], ""

        def flush():
            body = "\n".join(pending).strip()
            if len(HAN.findall(body)) >= 4 or ("图片文字 OCR" in heading and len(body) >= 5 and re.search(r"\d", body)):
                parts.append(Chunk(row["code"], row["name"], int(row["year"]), index+1, heading, body))
            pending.clear()

        for title, text, separate in segments:
            for piece in sentences(text):
                size = len("\n".join(pending))
                if pending and (separate or size+len(piece) > LIMIT or (title != heading and size >= 430)):
                    flush()
                if not pending:
                    heading = title
                pending.append(piece)
                if separate:
                    flush()
        flush()
    return pages, parts, record
