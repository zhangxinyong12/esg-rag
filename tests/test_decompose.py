"""查询分解：拆子问题+同义扩展；成功/失败回退/禁用三态；bailian 超时与单次尝试透传；
多路召回按块 id 去重合并（保留最高 RRF 分与该路分数快照）；重排候选池 20→60。"""
import os
import unittest
from unittest.mock import MagicMock, patch

from src.rag import bailian, decompose
from src.rag.pipeline_trace import PipelineTrace
from src.rag.search import Search

from test_pipeline_trace import Rows

Q = "圆通速递2024年的员工数量、研发投入、年收入和净收入分别是多少？"
SUBS = ["员工数量", "研发投入", "营业收入（年收入）", "净利润（净收入）"]

CHUNKS = [(11, "600519", "贵州茅台", 2025, 41, "环境", "正文甲", None),
          (12, "600519", "贵州茅台", 2025, 42, "治理", "正文乙", None),
          (13, "600519", "贵州茅台", 2025, 43, "社会", "正文丙", None)]


def queue_search(bm25_batches, dense_batches, chunks):
    """每次 BM25/稠密 SQL 依次返回下一批行（多路召回逐路不同结果）。"""
    s = Search.__new__(Search)
    s.index = "baseline"
    s.model = "test-model"
    s.reports = {("600519", 2025): {"id": 1, "name": "贵州茅台", "enabled": True,
                                    "title": "2025 年度可持续发展报告", "pages": 48,
                                    "path": "data/raw/2025/gzmt.pdf"}}
    calls = {"bm25": 0, "dense": 0}

    def execute(sql, params=None):
        if "sum(q.idf" in sql:
            i = calls["bm25"]
            calls["bm25"] += 1
            return Rows(bm25_batches[min(i, len(bm25_batches) - 1)])
        if "<=>" in sql:
            i = calls["dense"]
            calls["dense"] += 1
            return Rows(dense_batches[min(i, len(dense_batches) - 1)])
        if "c.id=ANY" in sql:
            return Rows(chunks)
        raise AssertionError(sql)

    s.db = MagicMock(execute=execute)
    return s


class PlanTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DECOMPOSE_ENABLED", None)

    def tearDown(self):
        os.environ.pop("DECOMPOSE_ENABLED", None)

    @patch.object(bailian, "generate",
                  return_value={"sub_queries": ["员工数量", "研发投入", "", "研发投入",
                                               "营业收入（年收入）", "净利润（净收入）"]})
    def test_plan_success_cleans_and_dedupes(self, generate):
        subs, error = decompose.plan(Q)
        self.assertEqual(subs, SUBS)  # 空串剔除、重复去重、保序
        self.assertIsNone(error)
        messages = generate.call_args.args[0]
        self.assertIn("年收入→营业收入", messages[0]["content"])  # 术语映射写进分解提示词
        self.assertIn("净收入→净利润", messages[0]["content"])
        self.assertIn(Q, messages[1]["content"])

    @patch.object(bailian, "generate", return_value={"sub_queries": [Q]})
    def test_plan_single_question_passthrough(self, generate):
        subs, error = decompose.plan(Q)
        self.assertEqual(subs, [Q])
        self.assertIsNone(error)

    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("qwen-flash 连接失败 ReadTimeout"))
    def test_plan_service_error_falls_back(self, generate):
        subs, error = decompose.plan(Q)
        self.assertIsNone(subs)
        self.assertEqual(error, "ServiceError")

    @patch.object(bailian, "generate", return_value={"facts": []})
    def test_plan_bad_format_falls_back(self, generate):
        subs, error = decompose.plan(Q)
        self.assertIsNone(subs)
        self.assertEqual(error, "bad_format")

    @patch.object(bailian, "generate")
    @patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"})
    def test_disabled_makes_no_call(self, generate):
        self.assertEqual(decompose.plan(Q), (None, None))
        generate.assert_not_called()

    def test_enabled_by_default(self):
        self.assertTrue(decompose.enabled())
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "off"}):
            self.assertFalse(decompose.enabled())


class GenerateParamTests(unittest.TestCase):
    @patch.object(bailian, "request",
                  return_value={"choices": [{"message": {"content": '{"sub_queries": ["a"]}'}}]})
    def test_generate_forwards_timeout_and_single_attempt(self, request):
        data = bailian.generate([{"role": "user", "content": "x"}], timeout=(3, 3), attempts=1)
        self.assertEqual(data, {"sub_queries": ["a"]})
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["timeout"], (3, 3))
        self.assertEqual(kwargs["attempts"], 1)


class MultiRankTests(unittest.TestCase):
    def test_multi_run_merge_keeps_highest_score(self):
        t = PipelineTrace()
        s = queue_search(
            bm25_batches=[[(11, "600519", 2025, 41, 5.0), (12, "600519", 2025, 42, 3.0)],
                          [(12, "600519", 2025, 42, 4.0), (13, "600519", 2025, 43, 2.0)]],
            dense_batches=[[], []], chunks=CHUNKS)
        hits = s.rank("问题", ({"600519"}, {2025}), queries=[("员工数量", "[0.1]"), ("净利润", "[0.2]")],
                      rerank=False, k=10, trace=t)
        by_key = {h.key: h for h in hits}
        # 块 12 两路都召回：保留第 2 路更高的 RRF 分与该路分数快照。
        self.assertEqual(by_key["600519-2025-42"].scores,
                         {"bm25": 4.0, "dense": None, "rrf": round(1 / 61, 4)})
        self.assertEqual(by_key["600519-2025-41"].scores["rrf"], round(1 / 61, 4))
        self.assertEqual(by_key["600519-2025-43"].scores["rrf"], round(1 / 62, 4))
        # 合并序按保留分降序，并列时先遇路稳定在前。
        self.assertEqual([h.key for h in hits],
                         ["600519-2025-41", "600519-2025-42", "600519-2025-43"])
        st = t.to_dict()["stages"]["recall"]
        self.assertEqual(st["total"], 3)   # 去重后候选数
        self.assertEqual(st["runs"], 2)
        self.assertEqual([c["key"] for c in st["candidates"]],
                         ["600519-2025-41", "600519-2025-42", "600519-2025-43"])

    def test_multi_run_empty_recall(self):
        t = PipelineTrace()
        s = queue_search(bm25_batches=[[], []], dense_batches=[[], []], chunks=CHUNKS)
        hits = s.rank("问题", ({"600519"}, {2025}), queries=[("a", "[0.1]"), ("b", "[0.2]")],
                      rerank=False, k=10, trace=t)
        self.assertEqual(hits, [])
        st = t.to_dict()["stages"]["recall"]
        self.assertEqual((st["candidates"], st["total"], st["runs"]), ([], 0, 2))

    def test_multi_run_rerank_pool_60(self):
        # 两路各 40 个块、重叠 20 → 去重后 60 个候选全部进入重排池（20→60）。
        bm1 = [(100 + i, "600519", 2025, 10 + i, 40.0 - i) for i in range(40)]
        bm2 = [(120 + i, "600519", 2025, 30 + i, 40.0 - i) for i in range(40)]
        chunks = [(cid, "600519", "贵州茅台", 2025, cid - 90, "环境", f"正文{cid}", None)
                  for cid in range(100, 160)]
        t = PipelineTrace()
        s = queue_search(bm25_batches=[bm1, bm2], dense_batches=[[], []], chunks=chunks)
        with patch.object(bailian, "rerank", return_value=list(range(60))) as rerank, \
                patch.object(bailian, "last_usage", return_value=None), \
                patch.object(bailian, "last_response", return_value={"output": {"results": []}}):
            hits = s.rank("问题", ({"600519"}, {2025}),
                          queries=[("a", "[0.1]"), ("b", "[0.2]")], rerank=True, k=8, trace=t)
        self.assertEqual(len(rerank.call_args.args[1]), 60)
        self.assertEqual(len(hits), 8)
        self.assertEqual(len(t.to_dict()["stages"]["rerank"]["candidates"]), 60)


if __name__ == "__main__":
    unittest.main()



if __name__ == "__main__":
    unittest.main()
