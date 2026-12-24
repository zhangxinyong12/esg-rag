"""以预先标注的物理页为单位，宏平均。评测时不调用重排或生成模型。"""
import json
from collections import defaultdict
from statistics import mean

import pypdfium2 as pdf

from . import bailian
from .corpus import CACHE, DATA, source_path, page_text
from .index import compact, normalize
from .search import scope
from .database import INDEX

LABELS = DATA / "rag_eval.jsonl"


def cases():
    return [json.loads(s) for s in LABELS.read_text(encoding="utf-8").splitlines()]


def verify(search):
    by_page = defaultdict(list)
    for code, year, page, body in search.db.execute("""
            SELECT r.code,r.year,c.page,c.body FROM chunks c JOIN reports r ON r.id=c.report_id"""):
        by_page[f"{code}-{year}-{page}"].append(compact(body))
    questions = cases()
    if len({item["question"] for item in questions}) != 17 or len(questions) != 17:
        raise ValueError("需要 17 道独立问题")
    count, failures = 0, []
    for item in questions:
        codes, years = scope(item["question"])
        for key, anchor in item["evidence"].items():
            code, year, page = key.split("-")
            if code not in codes or int(year) not in years:
                raise ValueError(f"问题与证据范围不一致 {key}")
            r = search.reports.get((code, int(year)))
            if not r:
                failures.append(key+" 未入库")
                continue
            # 不依赖解析缓存，重新从 PDF 读取指定物理页。
            with pdf.PdfDocument(source_path(r)) as doc:
                raw = page_text(doc[int(page)-1])
            if (not anchor or anchor not in compact(normalize(raw))
                    or not any(anchor in t for t in by_page[key])):
                failures.append(key+" 定位短语未命中原页或索引")
                continue
            count += 1
    if failures:
        raise ValueError(f"已核验 {count} 个定位语，其余需复核 " + "、".join(failures))
    print(f"核验通过，{len(questions)} 题，{count} 个原始 PDF 证据页")


def metrics(ranked, gold):
    positions = [i for i, key in enumerate(ranked, 1) if key in gold]
    return (sum(p <= 5 for p in positions) / len(gold),
            sum(p <= 10 for p in positions) / len(gold),
            1 / min(positions) if positions else 0.0)


def evaluate(search, models, cached_only=False, available_only=False):
    CACHE.mkdir(exist_ok=True)
    limit = search.db.execute("SELECT count(*) FROM pages").fetchone()[0]
    items = cases()
    if available_only:
        # 小样本部署只统计证据页已入库的题目，并在结果中注明实际口径。
        before = len(items)
        items = [item for item in items if all(
            (key.split("-")[0], int(key.split("-")[1])) in search.reports
            for key in item["evidence"])]
        print(f"可用样本 {len(items)}/{before} 题（--available-only，仅统计已入库范围）")
    qs = [item["question"] for item in items]
    filters = [scope(q) for q in qs]
    print("检索方式  Recall@5  Recall@10  MRR")

    def run(label, vectors, dense=False):
        results, scores = [], []
        for item, filt, vec in zip(items, filters, vectors):
            hits = search.rank(item["question"], filt, vec, dense_only=dense, k=limit)
            pages = [c.key for c in hits]
            score = metrics(pages, item["evidence"])
            scores.append(score)
            results.append(dict(question=item["question"], top10=pages[:10], scores=score))
        print(label, *(f"{mean(col):.4f}" for col in zip(*scores)), flush=True)
        (CACHE / f"{INDEX}-{label}.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")

    run("bm25", [None] * len(items))
    for model in models:
        query_vectors = search.prepare(model, qs, cached_only)
        run(model, query_vectors, True)
        run(model + "-rrf", query_vectors)
