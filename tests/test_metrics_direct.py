"""直答路径集成测试：run_pipeline 三路径分流（纯直答/混合/回退）与零 LLM 断言。"""
import unittest
from unittest.mock import patch

from src.rag import bailian

from test_pipeline_trace import fake_search

Q = "圆通速递2024和2025年净利润分别是多少？"
DIRECT_FACT = dict(id="1223374217", code="600233", name="圆通速递", year=2024,
                   title="圆通速递股份有限公司2024年年度报告", pages=301, page=8,
                   section="七、近三年主要会计数据和财务指标",
                   claim="圆通速递2024年归属于上市公司股东的净利润为401,233.39 万元",
                   quote="归属于上市公司股东的净利润 | 401,233.39")
ALL_RESULT = {"status": "all", "facts": [DIRECT_FACT],
              "matched": ["归属于上市公司股东的净利润"], "missing": []}
PARTIAL_RESULT = {"status": "partial", "facts": [DIRECT_FACT],
                  "matched": ["归属于上市公司股东的净利润"], "missing": ["员工总数"]}

ROWS = dict(
    bm25=[(1, "600519", 2025, 41, 3.0)],
    dense=[(1, "600519", 2025, 41, 0.1)],
    chunks=[(1, "600519", "贵州茅台", 2025, 41, "案例", "酿酒副产物转化为可降解材料", None)],
    pages=[("酿酒副产物转化为可降解材料",)],
    query_keys=[],)


class MetricsDirectTests(unittest.TestCase):
    @patch.object(bailian, "rerank")
    @patch.object(bailian, "queries")
    @patch.object(bailian, "generate")
    @patch("src.rag.api.Search")
    @patch("src.rag.metrics_query.query_metrics", return_value=ALL_RESULT)
    def test_pure_metric_question_never_touches_llm(self, qm, search_cls, generate, queries, rerank):
        fs = fake_search(**ROWS)
        fs.reports = {**fs.reports,
                      ("600233", 2024): dict(id="1223374217", name="圆通速递", enabled=True),
                      ("600233", 2025): dict(id="1225153858", name="圆通速递", enabled=True)}
        search_cls.return_value = fs
        """纯指标问题：零 LLM 调用，直答 facts 精确返回。"""
        from src.rag.api import run_pipeline
        r = run_pipeline(Q, ["600233"], [2024, 2025])
        self.assertEqual(r["outcome"]["status"], "direct_answer")
        self.assertEqual(r["outcome"]["facts"], [DIRECT_FACT])
        generate.assert_not_called()
        queries.assert_not_called()
        rerank.assert_not_called()
        self.assertIn("metrics_lookup", r["trace"].to_dict()["stages"])

    @patch("src.rag.api.Search")
    @patch("src.rag.tracing.record")
    @patch.object(bailian, "last_response", return_value={})
    @patch.object(bailian, "last_usage", return_value=("m", "a", 10, 5))
    @patch.object(bailian, "generate", return_value={"facts": [
        dict(source="600519-2025-41", claim="贵州茅台使用可降解材料", quote="酿酒副产物转化为可降解材料")]})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch("src.rag.metrics_query.query_metrics", return_value=PARTIAL_RESULT)
    def test_mixed_question_merges_direct_and_rag(self, qm, queries, rerank, generate,
                                                  last_usage, last_response, record, search_cls):
        fs = fake_search(**ROWS)
        fs.reports = {**fs.reports,
                      ("600233", 2024): dict(id="1223374217", name="圆通速递", enabled=True),
                      ("600233", 2025): dict(id="1225153858", name="圆通速递", enabled=True)}
        search_cls.return_value = fs
        """混合问题：直答 facts 前置 + RAG facts 后置合并。"""
        from src.rag.api import run_pipeline
        with patch("src.rag.api.routing.score_floor", return_value=None):
            r = run_pipeline(Q, ["600233"], [2024, 2025])
        self.assertEqual(r["outcome"]["status"], "ok")
        facts = r["outcome"]["facts"]
        self.assertEqual(facts[0], DIRECT_FACT)  # 直答前置
        self.assertEqual(len(facts), 2)          # RAG facts 后置合并
        st = r["trace"].to_dict()["stages"]
        self.assertEqual(st["metrics_lookup"]["status"], "partial")

    def test_unindexed_metric_falls_back_to_rag(self):
        """未收录指标：全未命中 → 纯 RAG 照旧（with-patch 形态，与复现脚本一致）。"""
        from unittest.mock import patch as _patch
        fs = fake_search(**ROWS)
        from src.rag import bailian as _b
        with _patch("src.rag.api.Search", return_value=fs), \
             _patch("src.rag.metrics_query.query_metrics", return_value={
                 "status": "none", "facts": [], "matched": [], "missing": []}), \
             _patch.object(_b, "queries", return_value=["[0.1]"]) as qm_mock, \
             _patch.object(_b, "rerank", return_value=[0]) as rr_mock, \
             _patch.object(_b, "generate", return_value={"facts": [
                 dict(source="600519-2025-41", claim="茅台开展验证", quote="酿酒副产物转化为可降解材料")]}) as gen_mock, \
             _patch.object(_b, "last_usage", return_value=("m", "a", 10, 5)), \
             _patch.object(_b, "last_response", return_value={}), \
             _patch("src.rag.tracing.record"):
            from src.rag.api import run_pipeline
            r = run_pipeline("贵州茅台 2025 年怎样利用酿酒副产物？", ["600519"], [2025])
            self.assertEqual(r["outcome"]["status"], "ok")
            self.assertGreaterEqual(len(r["outcome"]["facts"]), 1)
            gen_mock.assert_called()
            st = r["trace"].to_dict()["stages"]
            self.assertEqual(st["metrics_lookup"]["status"], "none")


if __name__ == "__main__":
    unittest.main()
