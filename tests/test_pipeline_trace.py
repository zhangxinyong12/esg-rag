"""问答全过程收集器与 search 各阶段埋点。trace=None 时行为与现状完全一致。"""
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

from src.rag import bailian, search
from src.rag.index import Chunk, digest
from src.rag.pipeline_trace import PipelineTrace
from src.rag.search import Search, context, grounded, scope


class TraceTests(unittest.TestCase):
    def test_trace_skeleton(self):
        t = PipelineTrace()
        self.assertEqual(t.to_dict(), {"version": 1, "stages": {}})
        with t.stage("recall"):
            pass
        d = t.to_dict()
        self.assertEqual(d["version"], 1)
        self.assertIn("recall", d["stages"])
        self.assertGreaterEqual(d["stages"]["recall"]["ms"], 0)

    def test_set_merges_into_same_stage(self):
        t = PipelineTrace()
        t.set("embed", model="m", cached=True)
        with t.stage("embed"):
            pass
        st = t.to_dict()["stages"]["embed"]
        self.assertEqual(st["model"], "m")
        self.assertIs(st["cached"], True)
        self.assertIn("ms", st)

    def test_stage_records_exception_ms(self):
        t = PipelineTrace()
        with self.assertRaises(RuntimeError), t.stage("generate"):
            raise RuntimeError("上游故障")
        self.assertIn("ms", t.to_dict()["stages"]["generate"])


class Rows(list):
    """同时支持迭代与 fetchone 的游标替身。"""

    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


def fake_search(bm25=(), dense=(), chunks=(), parents=(), pages=(), query_keys=()):
    """不连库的 Search 替身：按 SQL 特征返回合成行。db 用 MagicMock 以支持事务上下文。"""
    s = Search.__new__(Search)
    s.index = "baseline"
    s.model = "test-model"
    s.reports = {("600519", 2025): {"id": 1, "name": "贵州茅台", "enabled": True,
                                    "title": "2025 年度可持续发展报告", "pages": 48,
                                    "path": "data/raw/2025/gzmt.pdf"}}

    def execute(sql, params=None):
        if "sum(q.idf" in sql:
            return Rows(bm25)
        if "<=>" in sql:
            return Rows(dense)
        if "c.id=ANY" in sql:
            return Rows(chunks)
        if "FROM parents p" in sql:
            return Rows(parents)
        if "FROM pages p" in sql:
            return Rows(pages)
        if "rag.query_embeddings" in sql:
            return Rows((k,) for k in params[1] if k in query_keys)
        if "FROM metrics" in sql:
            return Rows()
        if "NOT EXISTS" in sql:
            return Rows()
        if "INSERT INTO citations" in sql:
            return Rows()
        raise AssertionError(sql)

    s.db = MagicMock(execute=execute)
    return s


SCORED_ROWS = dict(
    bm25=[(11, "600519", 2025, 41, 3.25), (12, "600519", 2025, 42, 2.5)],
    dense=[(12, "600519", 2025, 42, 0.05), (13, "600519", 2025, 41, 0.12)],
    chunks=[(11, "600519", "贵州茅台", 2025, 41, "环境", "正文甲", None),
            (12, "600519", "贵州茅台", 2025, 42, "治理", "字" * 500, None),
            (13, "600519", "贵州茅台", 2025, 41, "环境", "正文丙", None)])


class RankTraceTests(unittest.TestCase):
    def test_recall_stage_carries_scores_and_text(self):
        t = PipelineTrace()
        fake_search(**SCORED_ROWS).rank("贵州茅台2025年的环境措施", ({"600519"}, {2025}),
                                        vector="[0.1]", trace=t)
        st = t.to_dict()["stages"]["recall"]
        self.assertEqual(st["total"], 2)
        self.assertEqual(len(st["candidates"]), 2)
        first = st["candidates"][0]
        self.assertEqual(first["key"], "600519-2025-42")
        self.assertEqual(first["scores"], {"bm25": 2.5, "dense": 0.05, "rrf": round(1 / 62 + 1 / 61, 4)})
        self.assertEqual(first["report_id"], 1)
        self.assertEqual(first["text"], "字" * 200)  # 截断 200 字
        self.assertIn("ms", st)

    def test_pipeline_rerank_disabled(self):
        t = PipelineTrace()
        fake_search(**SCORED_ROWS).rank("问题", ({"600519"}, {2025}), vector="[0.1]",
                                        rerank=False, trace=t)
        self.assertEqual(t.to_dict()["stages"]["rerank"], {"enabled": False})

    @patch.object(bailian, "rerank")
    @patch.object(bailian, "last_usage", return_value=("m", "rerank", 5, 0))
    @patch.object(bailian, "last_response", return_value={"output": {"results": [
        {"index": 0, "relevance_score": 0.9}, {"index": 1, "relevance_score": 0.8}]}})
    def test_pipeline_rerank_enabled_records_orders(self, response, usage, rerank):
        rerank.return_value = [1, 0]  # 重排全局序：41 页块升到第 1
        t = PipelineTrace()
        hits = fake_search(**SCORED_ROWS).rank("问题", ({"600519"}, {2025}), vector="[0.1]",
                                               rerank=True, k=8, trace=t)
        st = t.to_dict()["stages"]["rerank"]
        self.assertIs(st["enabled"], True)
        self.assertEqual(st["model"], bailian.RERANK)
        self.assertIs(st["cached"], False)
        self.assertEqual(st["candidates"], [
            {"key": "600519-2025-41", "rerank_score": 0.8, "rank_fusion": 2, "rank_rerank": 1},
            {"key": "600519-2025-42", "rerank_score": 0.9, "rank_fusion": 1, "rank_rerank": 2}])
        self.assertEqual([h.key for h in hits], ["600519-2025-41", "600519-2025-42"])

    def test_trace_none_untouched(self):
        hits_plain = fake_search(**SCORED_ROWS).rank(
            "贵州茅台2025年的环境措施", ({"600519"}, {2025}), vector="[0.1]")
        t = PipelineTrace()
        hits_traced = fake_search(**SCORED_ROWS).rank(
            "贵州茅台2025年的环境措施", ({"600519"}, {2025}), vector="[0.1]", trace=t)
        self.assertEqual(hits_plain, hits_traced)
        self.assertIn("recall", t.to_dict()["stages"])


class ScopeEmbedTests(unittest.TestCase):
    def test_scope_stage_records_basis_and_error(self):
        t = PipelineTrace()
        codes, years = scope("贵州茅台2025年怎么管水？", trace=t)
        st = t.to_dict()["stages"]["scope"]
        self.assertEqual(st["companies"], ["600519"])
        self.assertEqual(st["years"], [2025])
        self.assertEqual(st["basis"]["names"], ["贵州茅台"])
        self.assertEqual(st["basis"]["years"], [2025])
        self.assertIs(st["basis"]["params"], False)
        # 显式参数时如实标注来源，结果与不传 trace 一致。
        codes2, years2 = scope("问题", ["贵州茅台"], [2025], trace=t)
        self.assertEqual((codes2, years2), (codes, years))
        self.assertIs(t.to_dict()["stages"]["scope"]["basis"]["params"], True)
        t2 = PipelineTrace()
        with self.assertRaises(ValueError):
            scope("中联重科2026年", trace=t2)
        self.assertIn("报告年", t2.to_dict()["stages"]["scope"]["error"])
        # trace 收集不改变解析结果。
        self.assertEqual(scope("贵州茅台2025年怎么管水？"),
                         scope("贵州茅台2025年怎么管水？", trace=PipelineTrace()))

    @patch.object(bailian, "queries")
    def test_embed_stage_records_model_and_cache(self, queries):
        queries.return_value = ["[0.1]"]
        t = PipelineTrace()
        fake_search().prepare("m1", ["问题"], trace=t)
        st = t.to_dict()["stages"]["embed"]
        self.assertEqual(st["model"], "m1")
        self.assertIs(st["cached"], False)  # 预检查缺向量 → 需要现算
        self.assertIn("ms", st)
        t2 = PipelineTrace()
        fake_search(query_keys=[digest("问题")]).prepare("m1", ["问题"], trace=t2)
        self.assertIs(t2.to_dict()["stages"]["embed"]["cached"], True)


class ContextGenerateTests(unittest.TestCase):
    def test_pipeline_context_budget_drops(self):
        # family 型父块：第二段超出 6144 token 预算被丢弃，如实出现在 dropped。
        small = "小段原文：废水资源回用。" * 20
        big = "超大段原文：排放监测与数据披露。" * 5000
        s = fake_search(parents=[(7, [[41, small], [42, big]])])
        hit = Chunk("600519", "贵州茅台", 2025, 41, "环境", "子块文本", 7)
        expanded = [Chunk("600519", "贵州茅台", 2025, 41, "环境", small, 7),
                    Chunk("600519", "贵州茅台", 2025, 42, "环境", big, 7)]
        t = PipelineTrace()
        packed, sources, size = context(s, [hit], trace=t)
        st = t.to_dict()["stages"]["context"]
        self.assertEqual([b["key"] for b in st["blocks"]], ["600519-2025-41"])
        self.assertEqual(st["blocks"][0]["text"], expanded[0].document)
        self.assertEqual(len(st["dropped"]), 1)
        self.assertEqual(st["dropped"][0]["reason"], "budget")
        self.assertEqual(st["dropped"][0]["key"], "600519-2025-42")
        # dropped 同样携带报告元数据，前端才能对丢块复用预览弹窗。
        self.assertEqual((st["dropped"][0]["code"], st["dropped"][0]["name"], st["dropped"][0]["year"]),
                         ("600519", "贵州茅台", 2025))
        self.assertEqual((st["dropped"][0]["title"], st["dropped"][0]["pages"]),
                         ("2025 年度可持续发展报告", 48))
        self.assertEqual(st["dropped"][0]["text"], expanded[1].document[:200])
        self.assertGreater(st["tokens_estimate"], 0)
        self.assertEqual(len(packed), 1)

    def test_context_no_break_still_records_empty_dropped(self):
        # 未触发预算截断时 dropped 也必须存在且为空：阶段 schema 保持一致。
        s = fake_search(parents=[(7, [[41, "第一段：废水资源回用。" * 10], [42, "第二段：排放监测。" * 10]])])
        hit = Chunk("600519", "贵州茅台", 2025, 41, "环境", "子块", 7)
        t = PipelineTrace()
        context(s, [hit], trace=t)
        st = t.to_dict()["stages"]["context"]
        self.assertEqual(len(st["blocks"]), 2)
        self.assertEqual(st["dropped"], [])

    @patch.object(bailian, "generate", return_value={"facts": []})
    def test_context_stage_baseline_blocks(self, generate):
        c = Chunk("600519", "贵州茅台", 2025, 41, "环境", "酿酒副产物转化为可降解材料。")
        s = fake_search(pages=[("酿酒副产物转化为可降解材料。",)])
        t = PipelineTrace()
        grounded("贵州茅台2025年怎么处理副产物？", [c], s, ({"600519"}, {2025}), trace=t)
        st = t.to_dict()["stages"]["context"]
        # 块携带报告元数据，前端才能复用预览弹窗跳原页。
        self.assertEqual(st["blocks"], [{"key": c.key, "report_id": 1, "page": 41,
                                         "section": "环境", "text": c.document,
                                         "code": "600519", "name": "贵州茅台", "year": 2025,
                                         "title": "2025 年度可持续发展报告", "pages": 48}])
        self.assertEqual(st["dropped"], [])
        self.assertEqual(st["tokens_estimate"], 0)  # baseline 无预算截断

    @patch.object(bailian, "generate")
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 123, 45))
    def test_generate_and_verify_stages(self, usage, generate):
        good = dict(source="600519-2025-41", claim="利用副产物开发可降解材料",
                    quote="酿酒副产物转化为可降解材料")
        bad = dict(source="600519-2025-41", claim="虚构引用", quote="模型编造的不存在引文内容")
        payload = json.dumps({"facts": [good, bad]}, ensure_ascii=False)
        generate.return_value = {"facts": [good, bad]}
        c = Chunk("600519", "贵州茅台", 2025, 41, "环境", "酿酒副产物转化为可降解材料，实现资源循环。")
        s = fake_search(pages=[("酿酒副产物转化为可降解材料，实现资源循环。",)])
        with patch.object(bailian, "last_response", return_value={
                "choices": [{"message": {"content": payload}}]}):
            t = PipelineTrace()
            facts, _ = grounded("贵州茅台2025年怎么处理副产物？", [c], s, ({"600519"}, {2025}), trace=t)
        st = t.to_dict()["stages"]
        self.assertEqual(st["generate"]["model"], bailian.CHAT)
        self.assertIs(st["generate"]["cached"], False)
        self.assertEqual(st["generate"]["usage"], {"total": 123, "output": 45})
        self.assertEqual(json.loads(st["generate"]["raw"]), {"facts": [good, bad]})
        self.assertEqual(st["generate"]["facts"], [good, bad])
        self.assertEqual(st["prompt"]["system"], search.PROMPT)
        self.assertIn("片段", st["prompt"]["user"])
        self.assertEqual(st["verify"]["facts"], [
            {"key": "600519-2025-41", "quote_ok": True, "page_ok": True, "shown": True},
            {"key": "600519-2025-41", "quote_ok": False, "page_ok": None, "shown": False}])
        self.assertEqual(len(facts), 1)  # bad 被校验剔除，结果不受 trace 影响

    @patch.object(bailian, "generate")
    @patch.object(bailian, "last_usage", return_value=None)
    def test_generate_cache_hit_marks_no_usage(self, usage, generate):
        fact = dict(source="600519-2025-41", claim="结论", quote="酿酒副产物转化为可降解材料")
        generate.return_value = {"facts": [fact]}
        c = Chunk("600519", "贵州茅台", 2025, 41, "环境", "酿酒副产物转化为可降解材料。")
        s = fake_search(pages=[("酿酒副产物转化为可降解材料。",)])
        with patch.object(bailian, "last_response", return_value={
                "choices": [{"message": {"content": json.dumps({"facts": [fact]})}}]}):
            t = PipelineTrace()
            grounded("问题", [c], s, ({"600519"}, {2025}), trace=t)
        st = t.to_dict()["stages"]["generate"]
        self.assertIs(st["cached"], True)
        self.assertIsNone(st["usage"])

    @patch.object(bailian, "generate")
    def test_grounded_trace_does_not_change_results(self, generate):
        fact = dict(source="600519-2025-41", claim="结论", quote="酿酒副产物转化为可降解材料")
        generate.return_value = {"facts": [fact]}
        c = Chunk("600519", "贵州茅台", 2025, 41, "环境", "酿酒副产物转化为可降解材料。")
        s = fake_search(pages=[("酿酒副产物转化为可降解材料。",)])
        plain = grounded("问题", [c], s, ({"600519"}, {2025}))
        traced = grounded("问题", [c], s, ({"600519"}, {2025}), trace=PipelineTrace())
        self.assertEqual(plain, traced)


if __name__ == "__main__":
    unittest.main()
