"""查询分解：拆子问题+同义扩展；成功/失败回退/禁用三态；bailian 超时与单次尝试透传；
多路召回按块 id 去重合并（保留最高 RRF 分与该路分数快照）；重排候选池 20→60；
/ask 端到端接线与生成端按子问题放宽上限。"""
import os
import unittest
from unittest.mock import MagicMock, patch

from src.rag import bailian, decompose
from src.rag.api import Question, ask
from src.rag.index import Chunk
from src.rag.pipeline_trace import PipelineTrace
from src.rag.search import Search, grounded

from test_pipeline_trace import Rows, fake_search

Q = "圆通速递2024年的员工数量、研发投入、年收入和净收入分别是多少？"
SUBS = ["员工数量", "研发投入", "营业收入（年收入）", "净利润（净收入）"]

CHUNKS = [(11, "600519", "贵州茅台", 2025, 41, "环境", "正文甲", None),
          (12, "600519", "贵州茅台", 2025, 42, "治理", "正文乙", None),
          (13, "600519", "贵州茅台", 2025, 43, "社会", "正文丙", None)]

YTO_ROWS = dict(bm25=[(21, "600233", 2024, 41, 3.25)],
                dense=[(21, "600233", 2024, 41, 0.1)],
                chunks=[(21, "600233", "圆通速递", 2024, 41, "环境",
                         "员工总数超过十万人，研发投入持续增长，营业收入稳步提升，净利润保持增长。", None)],
                pages=[("员工总数超过十万人，研发投入持续增长，营业收入稳步提升，净利润保持增长。",)])
YTO_FACT = dict(source="600233-2024-41", claim="员工总数超过十万人", quote="员工总数超过十万人")
YTO_REPORT = {("600233", 2024): {"id": 7, "name": "圆通速递", "enabled": True,
                                 "title": "2024 年度可持续发展报告", "pages": 98,
                                 "path": "data/raw/2025/yto.pdf"}}


def yto_search():
    s = fake_search(**YTO_ROWS)
    s.reports = YTO_REPORT
    return s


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
            wanted = set(params[0])
            return Rows([r for r in chunks if r[0] in wanted])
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

    @patch.object(bailian, "generate",
                  side_effect=[bailian.ServiceError("qwen-flash 连接失败 ReadTimeout"),
                               {"sub_queries": ["员工数量", "净利润（净收入）"]}])
    def test_retry_succeeds_on_second_attempt(self, generate):
        subs, error = decompose.plan(Q)
        self.assertEqual(subs, ["员工数量", "净利润（净收入）"])
        self.assertIsNone(error)
        self.assertEqual(generate.call_count, 2)
        # 每次尝试仍是单次请求：超时不叠加、无内部退避，最坏 3×3 秒由本层循环决定。
        self.assertEqual(generate.call_args.kwargs["timeout"], (3, 3))
        self.assertEqual(generate.call_args.kwargs["attempts"], 1)

    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("qwen-flash 连接失败 ReadTimeout"))
    def test_all_three_attempts_fail_falls_back(self, generate):
        subs, error = decompose.plan(Q)
        self.assertIsNone(subs)
        self.assertEqual(error, "ServiceError")
        self.assertEqual(generate.call_count, decompose.MAX_ATTEMPTS)  # 三次全失败才回退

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
        # 重排后按 子问题×公司×年度 分组交错：两路轮流占位，单维度不再挤占全部名额。
        self.assertEqual([h.key for h in hits],
                         ["600519-2025-10", "600519-2025-30", "600519-2025-11", "600519-2025-31",
                          "600519-2025-12", "600519-2025-32", "600519-2025-13", "600519-2025-33"])

    def test_multi_run_rerank_interleaves_sub_questions(self):
        # 第 1 路带双通道高分、进入序占满前列：交错仍须给第 2 路留出名额。
        bm1 = [(10 + i, "600519", 2025, 10 + i, 30.0 - i) for i in range(8)]
        d1 = [(10 + i, "600519", 2025, 10 + i, 0.05 + i * 0.01) for i in range(8)]
        bm2 = [(20 + i, "600519", 2025, 20 + i, 5.0) for i in range(8)]
        chunks = [(cid, "600519", "贵州茅台", 2025, cid, "环境", f"正文{cid}", None)
                  for cid in range(10, 28)]
        t = PipelineTrace()
        s = queue_search(bm25_batches=[bm1, bm2], dense_batches=[d1, []], chunks=chunks)
        with patch.object(bailian, "rerank", return_value=list(range(16))), \
                patch.object(bailian, "last_usage", return_value=None), \
                patch.object(bailian, "last_response", return_value={"output": {"results": []}}):
            hits = s.rank("问题", ({"600519"}, {2025}), queries=[("a", "[0.1]"), ("b", "[0.2]")],
                          rerank=True, k=8, trace=t)
        self.assertEqual([h.key for h in hits],
                         ["600519-2025-10", "600519-2025-20", "600519-2025-11", "600519-2025-21",
                          "600519-2025-12", "600519-2025-22", "600519-2025-13", "600519-2025-23"])


class AskDecomposeTests(unittest.TestCase):
    @patch("src.rag.tracing.record")
    @patch.object(bailian, "queries", return_value=["[0.1]", "[0.2]", "[0.3]", "[0.4]"])
    @patch.object(bailian, "generate", return_value={"facts": [YTO_FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 100, 30))
    @patch.object(bailian, "last_response",
                  return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=yto_search())
    def test_ask_decomposed_end_to_end(self, search, rerank, last_response, last_usage,
                                       generate, queries, record):
        with patch.object(decompose, "plan", return_value=(SUBS, None)) as plan:
            r = ask(Question(question=Q, debug=True))
        plan.assert_called_once_with(Q)
        self.assertEqual(queries.call_args.args[2], SUBS)  # 逐路嵌入全部子问题
        st = r["pipeline"]["stages"]
        self.assertEqual(st["decompose"]["sub_queries"], SUBS)
        self.assertIs(st["decompose"]["fallback"], False)
        self.assertIs(st["decompose"]["cached"], False)
        self.assertEqual(st["decompose"]["usage"], {"total": 100, "output": 30})
        self.assertEqual(st["recall"]["runs"], 4)
        messages = generate.call_args.args[0]
        self.assertIn("子问题", messages[1]["content"])  # 生成端拿到子问题列表
        self.assertIn("营业收入（年收入）", messages[1]["content"])
        self.assertEqual(r["facts"][0]["claim"], YTO_FACT["claim"])
        self.assertEqual(record.call_args.kwargs["status"], "ok")

    @patch("src.rag.tracing.record")
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [YTO_FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 100, 30))
    @patch.object(bailian, "last_response",
                  return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=yto_search())
    def test_ask_falls_back_on_decompose_failure(self, search, rerank, last_response,
                                                 last_usage, generate, queries, record):
        with patch.object(decompose, "plan", return_value=(None, "ServiceError")):
            r = ask(Question(question=Q, debug=True))
        st = r["pipeline"]["stages"]
        self.assertIs(st["decompose"]["fallback"], True)
        self.assertEqual(st["decompose"]["error"], "ServiceError")
        self.assertNotIn("runs", st["recall"])  # 回退原始问题单路检索
        self.assertEqual(r["facts"][0]["claim"], YTO_FACT["claim"])

    @patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"})
    @patch("src.rag.tracing.record")
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [YTO_FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 100, 30))
    @patch.object(bailian, "last_response",
                  return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=yto_search())
    def test_ask_disabled_keeps_legacy_trace(self, search, rerank, last_response, last_usage,
                                             generate, queries, record):
        with patch.object(decompose, "plan") as plan:
            r = ask(Question(question=Q, debug=True))
        plan.assert_not_called()
        st = r["pipeline"]["stages"]
        self.assertNotIn("decompose", st)
        self.assertNotIn("runs", st["recall"])
        self.assertEqual(r["facts"][0]["claim"], YTO_FACT["claim"])

    @patch("src.rag.tracing.record")
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [YTO_FACT]})
    @patch.object(bailian, "last_usage", return_value=None)
    @patch.object(bailian, "last_response",
                  return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=yto_search())
    def test_ask_single_sub_question_is_noop(self, search, rerank, last_response, last_usage,
                                             generate, queries, record):
        with patch.object(decompose, "plan", return_value=([Q], None)):
            r = ask(Question(question=Q, debug=True))
        st = r["pipeline"]["stages"]
        self.assertEqual(st["decompose"]["sub_queries"], [Q])
        self.assertIs(st["decompose"]["cached"], True)  # 无本次用量即缓存命中
        self.assertNotIn("runs", st["recall"])  # 单子问题按原始问题单路检索


class GroundedSubTests(unittest.TestCase):
    PHRASES = [f"{word}措施明确推行绿色包装改造" for word in "甲乙丙丁戊己庚辛"]
    TEXT = "。".join(PHRASES) + "。"
    C = Chunk("600233", "圆通速递", 2024, 41, "环境", TEXT)

    def make_search(self):
        s = fake_search(pages=[(self.TEXT,)])
        s.reports = YTO_REPORT
        return s

    def facts(self, n):
        return [dict(source="600233-2024-41", claim=f"结论{i}：{p}", quote=p)
                for i, p in enumerate(self.PHRASES[:n])]

    @patch.object(bailian, "generate")
    def test_per_sub_question_cap_allows_eight(self, generate):
        generate.return_value = {"facts": self.facts(8)}
        result, missing = grounded(Q, [self.C], self.make_search(), ({"600233"}, {2024}),
                                   sub_queries=SUBS)
        self.assertEqual(len(result), 8)  # 4 个子问题 × 每个最多 2 条

    @patch.object(bailian, "generate")
    def test_legacy_cap_still_two_per_pair(self, generate):
        generate.return_value = {"facts": self.facts(3)}
        result, _ = grounded(Q, [self.C], self.make_search(), ({"600233"}, {2024}))
        self.assertEqual(len(result), 2)  # 未分解：每公司每年仍最多 2 条

    @patch.object(bailian, "generate", return_value={"facts": [YTO_FACT]})
    def test_user_payload_carries_sub_queries_only_when_present(self, generate):
        t = PipelineTrace()
        grounded(Q, [self.C], self.make_search(), ({"600233"}, {2024}), trace=t, sub_queries=SUBS)
        user = t.to_dict()["stages"]["prompt"]["user"]
        self.assertIn("子问题", user)
        self.assertIn("净利润（净收入）", user)
        t2 = PipelineTrace()
        grounded(Q, [self.C], self.make_search(), ({"600233"}, {2024}), trace=t2)
        self.assertNotIn("子问题", t2.to_dict()["stages"]["prompt"]["user"])


if __name__ == "__main__":
    unittest.main()



if __name__ == "__main__":
    unittest.main()
