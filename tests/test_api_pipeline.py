"""/ask debug 参数与 pipeline 响应组装。debug=false 时响应结构与现状完全一致。"""
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from src.rag import bailian
from src.rag.api import Question, ask
from src.rag.search import EMPTY

from test_pipeline_trace import fake_search

FACT = dict(source="600519-2025-41", claim="利用酿酒副产物开发可降解材料",
            quote="酿酒副产物转化为可降解材料")
ROWS = dict(bm25=[(11, "600519", 2025, 41, 3.25)],
            dense=[(11, "600519", 2025, 41, 0.1)],
            chunks=[(11, "600519", "贵州茅台", 2025, 41, "环境", "酿酒副产物转化为可降解材料。", None)],
            pages=[("酿酒副产物转化为可降解材料。",)])
Q = "贵州茅台2025年怎样处理酿酒副产物？"


class AskPipelineTests(unittest.TestCase):
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0))
    @patch.object(bailian, "last_response", return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_without_debug_omits_pipeline(self, search_cls, rerank, last_response, last_usage, generate, queries):
        r = ask(Question(question=Q))
        self.assertNotIn("pipeline", r)
        self.assertEqual(r["message"], "")
        self.assertEqual(set(r["facts"][0]),
                         {"id", "code", "name", "year", "title", "pages", "page", "section", "claim", "quote"})

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0))
    @patch.object(bailian, "last_response", return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_with_debug_has_stages(self, search_cls, rerank, last_response, last_usage, generate, queries):
        plain = ask(Question(question=Q))
        traced = ask(Question(question=Q, debug=True))
        self.assertEqual(traced["facts"], plain["facts"])  # debug 只增不改
        self.assertEqual(traced["message"], plain["message"])
        p = traced["pipeline"]
        self.assertEqual(p["version"], 1)
        self.assertEqual(set(p["stages"]),
                         {"metrics_lookup", "routing", "scope", "decompose", "embed", "recall",
                          "rerank", "context", "prompt", "generate", "verify"})
        # 检索恒经重排：④ 恒为启用态并携带重排分与顺序对照。
        st = p["stages"]["rerank"]
        self.assertTrue(st["enabled"])
        self.assertFalse(st["cached"])
        self.assertEqual([c["rank_rerank"] for c in st["candidates"]], [1])
        self.assertTrue(p["stages"]["verify"]["facts"][0]["shown"])
        self.assertEqual(p["stages"]["scope"]["companies"], ["600519"])
        self.assertIn("text", p["stages"]["context"]["blocks"][0])

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": []})
    @patch("src.rag.api.Search", return_value=fake_search(bm25=[], dense=[], chunks=[], pages=[]))
    def test_ask_empty_recall_carries_pipeline(self, search_cls, generate, queries):
        r = ask(Question(question=Q, debug=True))
        self.assertEqual(r["facts"], [])
        self.assertEqual(r["message"], EMPTY)
        st = r["pipeline"]["stages"]
        self.assertEqual(st["scope"]["companies"], ["600519"])
        self.assertEqual(st["recall"]["total"], 0)
        self.assertEqual(st["recall"]["candidates"], [])

    def test_ask_too_many_combos_no_pipeline(self):
        with self.assertRaises(HTTPException) as ctx:
            ask(Question(question="很多公司", companies=["贵州茅台", "格力电器", "金风科技"],
                         years=[2022, 2023, 2024, 2025]))
        self.assertEqual(ctx.exception.status_code, 422)

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch("src.rag.api.Search")
    def test_ask_no_ready_reports_carries_pipeline(self, search_cls, queries):
        s = fake_search(bm25=[], dense=[], chunks=[], pages=[])
        s.reports = {("600519", 2025): dict(s.reports[("600519", 2025)], enabled=False)}
        search_cls.return_value = s
        r = ask(Question(question=Q, debug=True))
        self.assertEqual(r["facts"], [])
        self.assertIn("暂无已启用", r["message"])
        st = r["pipeline"]["stages"]
        self.assertEqual(st["scope"]["companies"], ["600519"])
        self.assertNotIn("recall", st)  # 未进入检索，部分过程如实为空

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("上游故障"))
    @patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0))
    @patch.object(bailian, "last_response", return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_upstream_failure_503_partial(self, search_cls, rerank, last_response, last_usage, generate, queries):
        r = ask(Question(question=Q, debug=True))
        self.assertEqual(r.status_code, 503)
        body = json.loads(r.body)
        self.assertIn("message", body)
        self.assertNotIn("detail", body)
        st = body["pipeline"]["stages"]
        self.assertIn("scope", st)
        self.assertIn("generate", st)  # 已尝试的阶段保留（含计时）
        self.assertNotIn("verify", st)

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("上游故障"))
    @patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0))
    @patch.object(bailian, "last_response", return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_upstream_failure_without_debug_keeps_detail(self, search_cls, rerank, last_response, last_usage, generate, queries):
        # debug=false 响应与现状完全一致：503 保持 {"detail": …}，无 pipeline。
        with self.assertRaises(HTTPException) as ctx:
            ask(Question(question=Q))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail, "模型服务或向量索引暂不可用，请联系管理员检查配置。")


if __name__ == "__main__":
    unittest.main()
