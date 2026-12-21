"""同一原件与问题上配对评估。金标只交给评分器，未完备语料仅做开发回归。"""
import argparse
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from contextlib import ExitStack, closing
from pathlib import Path
from statistics import mean, median

from . import bailian
from .corpus import CACHE, reports
from .database import connect
from .evaluate import LABELS
from .family import PROTOCOL
from .index import Chunk, compact, digest, normalize
from .search import Search, context, grounded, scope

FROZEN = "b8456210f4ac81a4696da1aabefc155526dc4c9855317605877146b4c23228c9"
BLIND = Path("/blind")


def dataset(blind):
    if not blind:
        return LABELS.read_bytes()
    ready = BLIND / "READY"
    sums = BLIND / "SHA256SUMS"
    if not (ready.is_file() and sums.is_file()):
        raise ValueError("独立测试集未封版")
    # 封印文件互相绑定后才解析任何问题。绝不把金标加入查询或提示词。
    seal = json.loads(ready.read_text(encoding="utf-8-sig"))
    if seal.get("status") != "frozen":
        raise ValueError("独立测试集未封版")
    manifest = sums.read_bytes()
    if hashlib.sha256(manifest).hexdigest() != seal.get("sha256sums_sha256"):
        raise ValueError("封印与校验清单不匹配")
    questions = None
    for line in manifest.decode("utf-8-sig").splitlines():
        expected, name = line.split(maxsplit=1)
        file = (BLIND / name.lstrip("*")).resolve()
        if not file.is_relative_to(BLIND) or not file.is_file():
            raise ValueError("测试集文件不存在或路径非法")
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected.lower():
            raise ValueError("测试集校验失败")
        if file.suffix == ".jsonl":
            if questions is not None:
                raise ValueError("需指定唯一的已校验问题文件")
            questions = data
    if not questions:
        raise ValueError("缺少已校验的问题文件")
    return questions


def units(item):
    """金标返回证据组：组间全部满足，组内任一页即可（盲测 v1 口径）。"""
    if "evidence_groups" in item:
        if item.get("answerable") is False:
            # 证据不足题只核查拒答，其核查背景不计入召回分母。
            return []
        anchors = lambda a: [*a.get("anchors", []), *a.get("visual_anchors", [])]
        return [[(f"{a['code']}-{a['year']}-{a['page']}", phrase)
                 for a in g["alternatives"] for phrase in anchors(a)]
                for g in item["evidence_groups"]]
    evidence = item["evidence"]
    if isinstance(evidence, dict):
        return [[pair] for pair in evidence.items()]
    return [[(f"{e['code']}-{e['year']}-{e['page']}", e["anchor"])] for e in evidence]


def group(gold):
    if not gold:
        return "拒答"
    keys = [key for g in gold for key, _ in g]
    companies, years, _ = zip(*(key.split("-") for key in keys))
    if len(set(companies)) > 1:
        return "跨公司"
    if len(set(years)) > 1:
        return "跨年度"
    # 组内等效备选页不改变所需事实数：单组即单页题，多组必答事实才算跨页。
    return "跨页" if len(gold) > 1 else "单页"


def contains(c, key, phrase):
    return c.key == key and bool(phrase) and compact(normalize(phrase)) in compact(normalize(c.text))


def score(hits, expanded, gold):
    if not gold:
        return {}
    pages = {c.key for c in hits[:max(PROTOCOL["cutoffs"])]}
    positions = []
    for g in gold:
        ranks = [i for i, c in enumerate(hits, 1)
                 if any(contains(c, key, phrase) for key, phrase in g)]
        positions.append(min(ranks) if ranks else 0)
    included = lambda g: any(any(contains(c, key, phrase) for c in expanded)
                             for key, phrase in g)
    result = {"mrr": max((1/p for p in positions if p), default=0),
              "context_recall": mean(included(g) for g in gold),
              "context_complete": int(all(included(g) for g in gold))}
    for k in PROTOCOL["cutoffs"]:
        result[f"recall@{k}"] = mean(0 < p <= k for p in positions)
        result[f"all@{k}"] = int(all(0 < p <= k for p in positions))
        # 页级命中只看报告与物理页，不要求锚点命中。
        top = {c.key for c in hits[:k]}
        result[f"page_recall@{k}"] = mean(any(key in top for key, _ in g) for g in gold)
    return result


def reference(c):
    return {"page": c.key, "text_sha256": digest(c.text), "parent": c.parent}


def run_one(search, q, filters, vector, generate):
    before = time.perf_counter()
    hits = search.rank(q, filters, vector, k=PROTOCOL["rank_pages"], rerank=False)
    after = time.perf_counter()
    prepared = context(search, hits)
    _, sources, size = prepared
    packed = time.perf_counter()
    facts, usage = [], None
    if generate and hits:
        facts, _ = grounded(q, hits, search, filters, prepared)
        usage = bailian.last_usage()
    cost = ((usage[2]-usage[3])*.15+usage[3]*1.5)/1e6 if usage else 0
    result = {"ranked": [reference(c) for c in hits], "context": [reference(c) for c in sources.values()],
              "tokens": size, "retrieval_ms": round((after-before)*1000, 2),
              "expand_ms": round((packed-after)*1000, 2),
              # 缓存命中的生成不产生真实耗时与费用，计时与计费都留空。
              "answer_ms": round((time.perf_counter()-packed)*1000, 2) if usage else None,
              "generation_yuan": cost, "usage": usage,
              "answer": [dict(page=c.key, claim=claim, quote=quote) for c, claim, quote in facts]
                        if generate else None}
    return result, hits, list(sources.values())


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        if row.get("excluded"):
            continue
        # 盲测按其题集类型分层统计；类型标签只在评测端使用，从不进入检索。
        for label in {"总体", row["type"], *(["多证据"] if row["units"] > 1 else []),
                      *([row["case_type"]] if row.get("case_type") else [])}:
            groups[label].append(row)
    summary = {}
    for label, items in groups.items():
        values = defaultdict(list)
        for row in items:
            for key, value in row["scores"].items():
                values[key].append(value)
        summary[label] = {"n": len(items), **{k: round(mean(v), 5) for k, v in values.items()},
                          "p50_retrieval_ms": median(r["retrieval_ms"] for r in items),
                          "p50_expand_ms": median(r["expand_ms"] for r in items),
                          "mean_tokens": round(mean(r["tokens"] for r in items), 1),
                          "generation_yuan": round(sum(r["generation_yuan"] for r in items), 7)}
    return summary


def snapshot(search):
    if search.index == "baseline":
        return search.db.execute("""SELECT id,sha256,sha256,'pdf-text-v1',enabled
                                    FROM reports ORDER BY id""").fetchall()
    version = "a.source_version" if search.index == "family" else "a.version"
    return search.db.execute(f"""SELECT r.id,r.sha256,a.checksum,{version},r.enabled FROM reports r
        JOIN artifacts a ON a.report_id=r.id ORDER BY r.id""").fetchall()


def experiment(blind=False, generate=False, offline=False, production=False):
    config = Path(__file__).with_name("protocol.json").read_text(encoding="utf-8")
    if digest(config) != FROZEN or bailian.DEFAULT != PROTOCOL["embedding"] or bailian.CHAT != PROTOCOL["generator"]:
        raise ValueError("协议或模型已变化，拒绝沿用此实验版本")
    if offline:
        os.environ["ESG_OFFLINE"] = "1"
    with ExitStack() as stack:
        arms = ({"baseline": Search("baseline")} if production else
                {arm: Search(meta["schema"]) for arm, meta in PROTOCOL["variants"].items()})
        for service in arms.values():
            stack.enter_context(closing(service.db))
        first = next(iter(arms.values()))
        baseline = snapshot(first)
        if not baseline or any(snapshot(s) != baseline for s in list(arms.values())[1:]):
            raise ValueError("A/B 语料版本不一致")
        if not all(row[4] for row in baseline):
            raise ValueError("存在停用报告，请在完整的评测副本执行")
        complete = len(baseline) == len(reports())
        if blind and not complete:
            raise ValueError("语料未完备，禁止盲测")
        data = dataset(blind)
        items = [json.loads(line) for line in data.decode("utf-8-sig").splitlines() if line.strip()]
        queries = [item["question"] for item in items]
        fingerprint = digest(json.dumps(baseline))
        dataset_sha = hashlib.sha256(data).hexdigest()
        stage = "baseline" if production else ("blind" if blind else "dev")
        name = f"{stage}-{dataset_sha[:10]}-{fingerprint[:10]}-{FROZEN[:8]}"
        if generate:
            name += "-qa"
        folder = CACHE / "experiments" / name
        folder.mkdir(parents=True, exist_ok=True)
        vectors = first.prepare(bailian.DEFAULT, queries, offline)
        if not production:
            arms["B"].prepare(bailian.DEFAULT, queries, True)
        result = {key: [] for key in arms}
        # 一次加载查询向量并共用。交替先后顺序，计时前预热固定分词器。
        context(first, [])
        for i, (item, query, vector) in enumerate(zip(items, queries, vectors)):
            qid = str(item.get("id", f"q{i+1:03}"))
            explicit = item.get("explicit_filters") or {}
            try:
                filters = scope(query, explicit.get("companies"), explicit.get("years"))
            except ValueError:
                filters = None
            gold = units(item)
            kind = group(gold)
            flat = [pair for g in gold for pair in g]
            # 不从金标推断过滤条件。未完备时仅在评分阶段标注缺件，不能算作成功拒答。
            unavailable = not complete and (not flat or any(
                (key.split("-")[0], int(key.split("-")[1])) not in first.reports for key, _ in flat))
            for arm in (list(arms) if i % 2 == 0 else list(reversed(arms))):
                if filters is None:
                    row = {"ranked": [], "context": [], "tokens": 0, "retrieval_ms": 0,
                           "expand_ms": 0, "answer": [] if generate else None,
                           "generation_yuan": 0}
                    hits, expanded = [], []
                else:
                    row, hits, expanded = run_one(arms[arm], query, filters, vector, generate)
                scores = score(hits, expanded, gold)
                if generate:
                    answer = row["answer"]
                    if gold:
                        scores["answered"] = int(bool(answer))
                        cited = {fact["page"] for fact in answer}
                        # 按独立证据组计分：组内任一等效页命中即满足，备选页不进分母。
                        scores["citation_page_recall"] = mean(
                            any(key in cited for key, _ in g) for g in gold)
                    else:
                        scores["refused"] = int(not answer)
                row.update(id=qid, question_sha256=digest(query), arm=arm, type=kind, units=len(gold),
                           case_type=item.get("type"), scores=scores, excluded=unavailable)
                result[arm].append(row)
        if any(snapshot(s) != baseline for s in arms.values()):
            raise ValueError("实验期间语料或启停状态变化，结果无效")
        metadata = dict(name=name, stage=stage, dataset_sha256=dataset_sha, protocol_sha256=FROZEN,
                        corpus_sha256=fingerprint, corpus=baseline, reports=len(baseline),
                        complete=complete, blind=blind, generated=generate, arms=list(arms), summary={})
        for arm, rows in result.items():
            (folder / f"{arm}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n"
                                                      for r in rows), encoding="utf-8")
            metadata["summary"][arm] = summary = summarize(rows)
            print(arm, len(baseline), "份", len(rows), "题", "仅开发回归" if not blind else "独立评测")
            print(summary.get("总体"))
        (folder / "run.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
        print("实验", name)


def rebuild(db, schema, refs):
    """按存储顺序、父 ID、物理页和文本摘要重建候选；哈希不符即拒绝，防止口径漂移。

    family 的 context 引用的是父段落展开文本，存于 parents.passages，
    与子块 chunks 的文本哈希不同，必须分别按各自来源校验。
    """
    parent = "c.parent_id" if schema == "family" else "NULL"
    by_page = defaultdict(list)
    rows = db.execute(f"""SELECT r.code,r.name,r.year,c.page,c.section,c.body,{parent}
        FROM {schema}.chunks c JOIN {schema}.reports r ON r.id=c.report_id WHERE r.enabled
        AND r.code=ANY(%s)""", (sorted({r["page"].split("-")[0] for r in refs}),)).fetchall()
    for code, name, year, page, section, body, pid in rows:
        by_page[f"{code}-{year}-{page}"].append(Chunk(code, name, year, page, section, body, pid))
    if schema == "family":
        ids = sorted({r["parent"] for r in refs if r.get("parent") is not None})
        if ids:
            for pid, code, name, year, passages in db.execute(
                    f"""SELECT p.id,r.code,r.name,r.year,p.passages FROM {schema}.parents p
                    JOIN {schema}.reports r ON r.id=p.report_id WHERE p.id=ANY(%s)""",
                    (ids,)).fetchall():
                for page, text in passages:
                    by_page[f"{code}-{year}-{page}"].append(
                        Chunk(code, name, year, page, "", text, pid))
    out = []
    for ref in refs:
        found = next((c for c in by_page.get(ref["page"], [])
                      if digest(c.text) == ref["text_sha256"]
                      and (ref.get("parent") is None or c.parent == ref["parent"])), None)
        if found is None:
            raise ValueError(f"候选与当前语料不一致 {ref['page']}，请勿跨版本重算")
        out.append(found)
    return out


def rescore(name, full=False):
    """从已保存的逐题输出离线重算：不重新检索、不调用模型、不补跑生成。

    默认只按逐题 id、已存回答和证据组重算生成类指标（引用召回按组计分），
    保留原有检索分、计费、时延等全部原始记录；--full 另需按父 ID、物理页与
    哈希重建候选后重算检索指标。结果写入 <实验名>-rescore 新版本目录，
    原目录不被覆盖。
    """
    if not re.fullmatch(r"(?:baseline|blind|dev)-[0-9a-f]{10}-[0-9a-f]{10}-[0-9a-f]{8}(?:-qa)?",
                        name):
        raise ValueError("实验名格式错误")
    root = (CACHE / "experiments").resolve()
    folder = (root / name).resolve()
    if not folder.is_relative_to(root):
        raise ValueError("非法实验目录")
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    stage = name.split("-")[0]
    blind = stage == "blind"
    if run["protocol_sha256"] != FROZEN or run["name"] != name:
        raise ValueError("实验标识或版本错误")
    if bool(run.get("blind")) != blind or run.get("generated", False) != name.endswith("-qa"):
        raise ValueError("实验类型与名称不一致")
    data = dataset(blind)
    items = {digest(json.loads(line)["question"]): json.loads(line)
             for line in data.decode("utf-8-sig").splitlines() if line.strip()}
    arms = run.get("arms") or [k for k in ("baseline", "A", "B") if k in run.get("summary", {})]
    if not arms:
        raise ValueError("run.json 缺少分组信息")
    schemas = {"baseline": "rag"} if stage == "baseline" else \
        {arm: PROTOCOL["variants"][arm]["schema"] for arm in arms}
    dest = root / (name + "-rescore")
    dest.mkdir(parents=True, exist_ok=False)
    with ExitStack() as stack:
        databases = {schema: stack.enter_context(closing(connect(index=schema)))
                     for schema in (set(schemas.values()) if full else ())}
        for arm in arms:
            rows = [json.loads(line)
                    for line in (folder / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines()]
            for row in rows:
                if row["arm"] != arm:
                    raise ValueError("无效实验行")
                item = items.get(row["question_sha256"])
                if item is None:
                    raise ValueError("逐题记录与题集不匹配 " + row.get("id", "?"))
                gold = units(item)
                if full:
                    db = databases[schemas[arm]]
                    hits = rebuild(db, schemas[arm], row["ranked"])
                    expanded = rebuild(db, schemas[arm], row["context"])
                    row["scores"] = score(hits, expanded, gold)
                # 生成类指标只依赖已存回答与证据组，始终按组口径重算。
                if run.get("generated"):
                    scores = row["scores"]
                    answer = row["answer"] or []
                    if gold:
                        scores["answered"] = int(bool(row["answer"]))
                        cited = {fact["page"] for fact in answer}
                        scores["citation_page_recall"] = mean(
                            any(key in cited for key, _ in g) for g in gold)
                    else:
                        scores["refused"] = int(not answer)
            (dest / f"{arm}.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")
            run["summary"][arm] = summary = summarize(rows)
            print(arm, "重算", len(rows), "题")
            print(summary.get("总体"))
    run["rescore"] = {"from": name, "mode": "full" if full else "citation",
                      "note": "检索与生成未重跑；计时与费用沿用原记录"}
    (dest / "run.json").write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    print("重算完成", dest.name)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--blind", action="store_true")
    cli.add_argument("--generate", action="store_true")
    cli.add_argument("--offline", action="store_true")
    cli.add_argument("--baseline", action="store_true", help="单独记录已经上线的 PDF 文本回归")
    cli.add_argument("--rescore", help="从已保存的逐题输出离线重算指标")
    cli.add_argument("--full", action="store_true",
                     help="配合 --rescore：按哈希重建候选并重算全部检索指标")
    args = cli.parse_args()
    if args.full and not args.rescore or args.rescore and (args.blind or args.generate
                                                           or args.offline or args.baseline):
        cli.error("--rescore 可单独使用，或仅搭配 --full")
    try:
        if args.rescore:
            rescore(args.rescore, args.full)
        else:
            experiment(args.blind, args.generate, args.offline, args.baseline)
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        raise SystemExit(str(exc))
