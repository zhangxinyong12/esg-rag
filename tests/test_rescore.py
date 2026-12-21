"""离线重算回归：A/B 两种真实结构、等效证据组、原结果不被覆盖。"""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import Mock

from src.rag.experiment import FROZEN, rebuild, rescore
from src.rag.evaluate import cases
from src.rag.index import Chunk, digest


def stored_row(arm, item, scores_old, answer_pages=None):
    """模拟旧版平铺评分保存的行：引用页与文本摘要齐备，检索分待重算。"""
    return dict(arm=arm, question_sha256=digest(item["question"]), units=len(item["evidence"]),
                type="单页", tokens=30, retrieval_ms=3.0, expand_ms=2.0, answer_ms=None,
                generation_yuan=0.0123, excluded=False,
                ranked=[dict(page=k, text_sha256=hashlib.sha256(("块" + k).encode()).hexdigest(),
                             parent=None) for k in ("600519-2025-41", "600519-2025-42")],
                context=[dict(page=k, text_sha256=hashlib.sha256(("段" + k).encode()).hexdigest(),
                              parent=None) for k in ("600519-2025-41", "600519-2025-42")],
                answer=[dict(page=p, claim="结论", quote="引文") for p in (answer_pages or [])],
                scores=dict(scores_old))


class CitationRescoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        patcher = unittest.mock.patch("src.rag.experiment.CACHE", self.cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.item = cases()[0]  # 单证据开发题
        sha = "a" * 64
        self.name = f"dev-{sha[:10]}-{'1'*10}-{'3'*8}-qa"
        run = dict(name=self.name, stage="dev", dataset_sha256=sha,
                   corpus_sha256="b" * 64, protocol_sha256=FROZEN, corpus=[], reports=80,
                   complete=True, blind=False, generated=True, arms=["A", "B"],
                   summary={"A": {}, "B": {}})
        folder = self.cache / "experiments" / self.name
        folder.mkdir(parents=True)
        self.original = {}
        for arm in ("A", "B"):
            rows = [stored_row(arm, self.item,
                               {"recall@5": 1.0, "citation_page_recall": 0.0,
                                "answered": 1, "mrr": 0.5},
                               answer_pages=[k.split("-")[0] + "-" + k.split("-")[1] + "-99"])
                    for k in self.item["evidence"]]  # 旧口径错引了其他页
            self.original[arm] = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
            (folder / f"{arm}.jsonl").write_text(self.original[arm], encoding="utf-8")
        (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")

    def test_citation_only_by_groups_keeps_originals(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rescore(self.name)
        out = buf.getvalue()
        self.assertIn("重算完成", out)
        # 原目录逐字节不变。
        folder = self.cache / "experiments" / self.name
        for arm in ("A", "B"):
            self.assertEqual((folder / f"{arm}.jsonl").read_text(encoding="utf-8"),
                             self.original[arm])
        # 新版本目录按组重算：引用页不在证据组内则各组均不满足。
        rescored = json.loads((self.cache / "experiments" / (self.name + "-rescore")
                               / "A.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(rescored["scores"]["citation_page_recall"], 0.0)
        self.assertEqual(rescored["scores"]["answered"], 1)
        self.assertEqual(rescored["scores"]["recall@5"], 1.0)  # 检索分保留
        self.assertEqual(rescored["answer_ms"], None)          # 时延费用原样保留
        self.assertEqual(rescored["generation_yuan"], 0.0123)
        run = json.loads((self.cache / "experiments" / (self.name + "-rescore")
                          / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(run["rescore"]["mode"], "citation")

    def test_cited_alternative_satisfies_group(self):
        page = next(iter(self.item["evidence"]))  # 组内唯一金标页
        folder = self.cache / "experiments" / self.name
        rows = [stored_row("A", self.item, {"citation_page_recall": 0.0, "answered": 1},
                           answer_pages=[page])]
        (folder / "A.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n"
                                                for r in rows), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            rescore(self.name)
        rescored = json.loads((self.cache / "experiments" / (self.name + "-rescore")
                               / "A.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(rescored["scores"]["citation_page_recall"], 1.0)

    def test_refusal_cases_scored_without_recall_denominator(self):
        folder = self.cache / "experiments" / self.name
        empty = dict(question="证据不足的拒答题？", evidence={})
        rows = [stored_row("A", empty, {"refused": 0}, answer_pages=[])]
        (folder / "A.jsonl").write_text(json.dumps(rows[0], ensure_ascii=False)+"\n",
                                        encoding="utf-8")
        # 题集里没有这题 → 必须拒绝而不是静默跳过。
        with self.assertRaisesRegex(ValueError, "题集不匹配"):
            with contextlib.redirect_stdout(io.StringIO()):
                rescore(self.name)


class RebuildTests(unittest.TestCase):
    """A（mineru 子块）与 B（family 父段+子块）两种真实结构。"""

    def setUp(self):
        self.child_text = "子块原文：废水资源回用"
        self.passage_text = "父段展开原文：废水资源回用与排放监测"
        self.db = Mock()

        def execute(sql, params=None):
            # psycopg 的 execute 返回游标；测试替身只需 fetchall()。
            if "FROM mineru.chunks" in sql:
                rows = [("600519", "贵州茅台", 2025, 41, "环境", self.child_text, None)]
            elif "FROM family.chunks" in sql:
                rows = [("600519", "贵州茅台", 2025, 41, "环境", self.child_text, 7)]
            elif "FROM family.parents" in sql:
                rows = [(7, "600519", "贵州茅台", 2025, [[41, self.passage_text],
                                                         [42, "父段第二页原文"]])]
            else:
                raise AssertionError(sql)
            return Mock(fetchall=Mock(return_value=rows))

        self.db.execute.side_effect = execute

    def test_mineru_child_chunk_hash(self):
        refs = [dict(page="600519-2025-41", text_sha256=digest(self.child_text), parent=None)]
        chunks = rebuild(self.db, "mineru", refs)
        self.assertEqual(chunks[0].key, "600519-2025-41")
        self.assertIsNone(chunks[0].parent)

    def test_family_parent_passage_differs_from_child_hash(self):
        # context 引用父段展开文本，哈希不同于同页子块，且必须按父 ID 校验。
        refs = [dict(page="600519-2025-41", text_sha256=digest(self.passage_text), parent=7)]
        chunks = rebuild(self.db, "family", refs)
        self.assertEqual(chunks[0].text, self.passage_text)
        self.assertEqual(chunks[0].parent, 7)
        # ranked 引用是子块：同页子块哈希加同一父 ID 必须解析为子块本身。
        child_ref = dict(page="600519-2025-41", text_sha256=digest(self.child_text), parent=7)
        self.assertEqual(rebuild(self.db, "family", [child_ref])[0].text, self.child_text)
        # 未知哈希或父 ID 不符都不得通过。
        unknown = dict(page="600519-2025-41", text_sha256=digest("语料中不存在的文本"), parent=7)
        with self.assertRaisesRegex(ValueError, "语料不一致"):
            rebuild(self.db, "family", [unknown])
        wrong_parent = dict(page="600519-2025-41", text_sha256=digest(self.passage_text),
                            parent=8)
        with self.assertRaisesRegex(ValueError, "语料不一致"):
            rebuild(self.db, "family", [wrong_parent])

    def test_order_and_multi_page_passages(self):
        refs = [dict(page="600519-2025-42", text_sha256=digest("父段第二页原文"), parent=7),
                dict(page="600519-2025-41", text_sha256=digest(self.child_text), parent=None)]
        chunks = rebuild(self.db, "family", refs)
        self.assertEqual([c.key for c in chunks], [r["page"] for r in refs])


if __name__ == "__main__":
    unittest.main()
