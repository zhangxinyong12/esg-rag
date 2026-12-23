"""线上 /ask 埋点：payload 结构与隐私边界、配置降级告警、超时与 5xx 只记日志不影响问答。"""
import json
import os
import re
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fastapi import HTTPException

from src.rag import bailian, tracing
from src.rag.api import Question, ask
from src.rag.database import INDEX
from src.rag.pipeline_trace import PipelineTrace
from src.rag.search import PROMPT
from test_pipeline_trace import fake_search

Q = "贵州茅台2025年怎样处理酿酒副产物？"
CLAIM = "利用酿酒副产物开发可降解材料"
QUOTE = "酿酒副产物转化为可降解材料"
CHUNK_TEXT = "酿酒副产物转化为可降解材料。回收体系覆盖全部生产基地。"
FACT = dict(source="600519-2025-41", claim=CLAIM, quote=QUOTE)
ROWS = dict(bm25=[(11, "600519", 2025, 41, 3.25)],
            dense=[(11, "600519", 2025, 41, 0.1)],
            chunks=[(11, "600519", "贵州茅台", 2025, 41, "环境", CHUNK_TEXT, None)],
            pages=[(CHUNK_TEXT,)])


def wait_request(server, timeout=5.0):
    """轮询等待埋点请求到达 mock OTLP 服务（发送在后台线程，完成时机不定）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.requests:
            return server.requests[0]
        time.sleep(0.05)
    raise AssertionError("埋点请求未到达 mock OTLP 服务")


class FakeOTLP(ThreadingHTTPServer):
    """最小 OTLP 替身：记录收到的 POST，可指定状态码与延迟，复现 500 与慢端点。"""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.code, self.delay = 200, 0.0
        self.requests = []       # (path, body bytes) 到达即记录（先于延迟响应）
        self.auths = set()

    def port(self):
        return self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        size = int(self.headers.get("Content-Length", 0))
        server.requests.append((self.path, self.rfile.read(size)))
        server.auths.add(self.headers.get("Authorization", ""))
        if server.delay:
            time.sleep(server.delay)
        try:  # 客户端可能已超时断开，写响应失败仅表示对端放弃。
            self.send_response(server.code)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except OSError:
            pass


ENV_KEYS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
            "LANGFUSE_OTLP_ENDPOINT", "LANGFUSE_TRACING_ENABLED")


class TracingEnv:
    """测试基座：隔离 LANGFUSE_* 环境变量并指向 mock OTLP 服务。"""

    def setUp(self):
        self.server = FakeOTLP()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        # Windows 上必须先退出 serve_forever 再关闭监听 socket；addCleanup 逆序执行。
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        saved = {key: os.environ.pop(key, None) for key in ENV_KEYS}

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        os.environ.update({"LANGFUSE_PUBLIC_KEY": "pk-unit", "LANGFUSE_SECRET_KEY": "sk-unit",
                           "LANGFUSE_OTLP_ENDPOINT": f"http://127.0.0.1:{self.server.port()}/api/public/otel"})
        tracing._warned = False

    def record(self, **kwargs):
        base = dict(question=Q, pipeline=None, index="baseline", status="ok",
                    scope=(["600519"], [2025]), facts=[], message="", duration_ms=1.0)
        base.update(kwargs)
        return tracing.record(**base)

    def one_span(self, request):
        return json.loads(request[1])["resourceSpans"][0]["scopeSpans"][0]["spans"][0]

    def spans(self, request):
        return json.loads(request[1])["resourceSpans"][0]["scopeSpans"][0]["spans"]

    def attributes(self, span):
        return {a["key"]: a["value"]["stringValue"] for a in span["attributes"]}


class ConfigTests(TracingEnv, unittest.TestCase):
    def test_missing_keys_disable_and_warn_once(self):
        os.environ.pop("LANGFUSE_PUBLIC_KEY")
        os.environ.pop("LANGFUSE_SECRET_KEY")
        with self.assertLogs(tracing.logger, level="WARNING") as captured:
            self.assertIsNone(self.record())
            self.assertIsNone(self.record())  # 同进程只告警一次
        self.assertEqual(len(captured.output), 1)
        self.assertIn("自动禁用", captured.output[0])
        self.assertEqual(self.server.requests, [])

    def test_env_disabled_makes_no_request(self):
        with unittest.mock.patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}):
            self.assertIsNone(self.record())
        time.sleep(0.2)
        self.assertEqual(self.server.requests, [])

    def test_env_switch_values(self):
        for value in ("0", "false", "FALSE", "No", "off"):
            with unittest.mock.patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": value}):
                self.assertIsNone(self.record(), value)
        for value in ("", "true", "1", "yes"):
            with unittest.mock.patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": value}):
                thread = self.record()
                self.assertIsNotNone(thread, repr(value))
                thread.join(5)
        self.assertGreaterEqual(len(self.server.requests), 4)

    def test_invalid_endpoint_disables_with_warning(self):
        with unittest.mock.patch.dict(os.environ, {"LANGFUSE_OTLP_ENDPOINT": "127.0.0.1:3001/api/public/otel"}):
            with self.assertLogs(tracing.logger, level="WARNING"):
                self.assertIsNone(self.record())
        self.assertEqual(self.server.requests, [])


class SendTests(TracingEnv, unittest.TestCase):
    def pipeline(self):
        t = PipelineTrace()
        t.stages.update({
            "routing": {"ms": 0.1, "route": "pass",
                        "floor": {"top_score": 0.0328, "threshold": 0.016, "triggered": False}},
            "scope": {"ms": 0.5, "companies": ["600519"], "years": [2025]},
            "decompose": {"ms": 4.0, "sub_queries": ["员工数量", "净利润（净收入）"],
                          "fallback": False, "model": bailian.CHAT, "cached": False,
                          "usage": {"total": 100, "output": 30}},
            "embed": {"ms": 1.0, "model": "m", "cached": False, "usage": {"total": 12, "output": 0}},
            "recall": {"ms": 2.0, "total": 42, "candidates": [{"text": CHUNK_TEXT}]},
            "rerank": {"ms": 3.0, "enabled": True, "cached": False, "usage": {"total": 7, "output": 3},
                       "candidates": [{} for _ in range(20)]},
            "context": {"ms": 0.2, "blocks": [{"text": CHUNK_TEXT}], "tokens_estimate": 900},
            "prompt": {"ms": 0.1, "system": PROMPT, "user": "问题与片段"},
            "generate": {"ms": 8.0, "cached": True, "usage": None, "raw": "模型原始返回",
                         "leak": {"hit": "返回JSON"}},
            "verify": {"ms": 1.0, "facts": []}})
        return t

    def test_payload_structure_and_privacy(self):
        facts = [dict(code="600519", name="贵州茅台", year=2025, page=41, claim=CLAIM,
                      quote=QUOTE, section="环境")]
        thread = self.record(pipeline=self.pipeline(), index="family", scope=(["600519"], [2025]),
                             facts=facts, message="2024 证据不足，无法比较。", duration_ms=123.45)
        self.assertIsNotNone(thread)
        thread.join(5)
        self.assertEqual(len(self.server.requests), 1)
        path, body = self.server.requests[0]
        self.assertEqual(path, "/api/public/otel/v1/traces")
        self.assertTrue(self.server.auths and next(iter(self.server.auths)).startswith("Basic "))
        span = self.one_span((path, body))
        self.assertEqual(span["name"], "ask")
        self.assertEqual(span["kind"], 1)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{32}", span["traceId"]))
        self.assertTrue(re.fullmatch(r"[0-9a-f]{16}", span["spanId"]))
        self.assertEqual(int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"]), 123450000)
        attrs = self.attributes(span)
        self.assertEqual(attrs["langfuse.trace.name"], "ask")
        self.assertEqual(json.loads(attrs["langfuse.observation.input"]),
                         {"question": Q, "companies": ["600519"], "years": [2025]})
        self.assertEqual(json.loads(attrs["langfuse.observation.output"]),
                         {"message": "2024 证据不足，无法比较。",
                          "facts": [{"claim": CLAIM, "company": "贵州茅台", "year": 2025, "page": 41}]})
        self.assertEqual(attrs["langfuse.trace.metadata.index"], "family")
        self.assertEqual(attrs["langfuse.trace.metadata.status"], "ok")
        self.assertEqual(attrs["langfuse.trace.metadata.duration_ms"], "123.45")
        self.assertEqual(attrs["langfuse.trace.metadata.stage_scope_ms"], "0.5")
        self.assertEqual(attrs["langfuse.trace.metadata.stage_generate_ms"], "8.0")
        self.assertEqual(attrs["langfuse.trace.metadata.routing_route"], "pass")
        self.assertEqual(attrs["langfuse.trace.metadata.floor_triggered"], "false")
        self.assertEqual(attrs["langfuse.trace.metadata.leak_filtered"], "true")
        self.assertEqual(attrs["langfuse.trace.metadata.sub_queries"],
                         '["员工数量", "净利润（净收入）"]')  # 子问题数组进 metadata
        self.assertNotIn("langfuse.trace.metadata.decompose_fallback", attrs)
        self.assertEqual(attrs["langfuse.trace.metadata.cached_embed"], "false")
        self.assertEqual(attrs["langfuse.trace.metadata.cached_generate"], "true")
        self.assertEqual(attrs["langfuse.trace.metadata.usage_embed_total"], "12")
        self.assertEqual(attrs["langfuse.trace.metadata.usage_rerank_output"], "3")
        self.assertNotIn("usage_generate_total", attrs)  # 缓存命中即无本次用量
        self.assertEqual(attrs["langfuse.trace.metadata.candidates_recall"], "42")
        self.assertEqual(attrs["langfuse.trace.metadata.candidates_rerank"], "20")
        self.assertEqual(attrs["langfuse.trace.metadata.candidates_facts"], "1")
        text = body.decode("utf-8")
        self.assertNotIn(QUOTE, text)            # 引文与块原文不进 payload
        self.assertNotIn(CHUNK_TEXT, text)
        self.assertNotIn("模型原始返回", text)     # 生成原始返回不进 payload
        self.assertNotIn("中文ESG报告研究助手", text)  # prompt 全文不进 payload

    def test_timeout_discards_and_only_logs(self):
        self.server.delay = 1.0
        with self.assertLogs(tracing.logger, level="WARNING") as captured:
            with unittest.mock.patch.object(tracing, "_TIMEOUT", 0.3):
                thread = self.record()
                self.assertIsNotNone(thread)
                thread.join(5)
        self.assertTrue(any("ReadTimeout" in m for m in captured.output))
        self.assertEqual(len(self.server.requests), 1)  # 请求到达但对端已放弃

    def test_endpoint_500_only_logs(self):
        self.server.code = 500
        with self.assertLogs(tracing.logger, level="WARNING") as captured:
            thread = self.record()
            self.assertIsNotNone(thread)
            thread.join(5)
        self.assertTrue(any("HTTP 500" in m for m in captured.output))


class ChildObservationTests(TracingEnv, unittest.TestCase):
    """成本子观测：GENERATION 类型、模型名与结构化用量，父子关系与缓存跳过。"""

    def test_children_carry_model_and_usage(self):
        t = PipelineTrace()
        t.stages.update({
            "scope": {"ms": 0.5},
            # 分解调用带模型与用量但不进成本子观测清单：只记 metadata，不新增子观测。
            "decompose": {"ms": 4.0, "model": bailian.CHAT, "cached": False,
                          "sub_queries": ["员工数量"], "usage": {"total": 100, "output": 30}},
            "embed": {"ms": 1.0, "model": bailian.DEFAULT, "cached": False,
                      "usage": {"total": 12, "output": 0}},
            "recall": {"ms": 2.0, "total": 42},
            "rerank": {"ms": 3.0, "enabled": True, "model": bailian.RERANK, "cached": False,
                       "usage": {"total": 7, "output": 3}},
            "context": {"ms": 0.2},
            "prompt": {"ms": 0.1},
            "generate": {"ms": 8.0, "model": bailian.CHAT, "cached": False,
                         "usage": {"total": 88, "output": 41}},
            "verify": {"ms": 1.0}})
        thread = self.record(pipeline=t)
        self.assertIsNotNone(thread)
        thread.join(5)
        all_spans = self.spans(self.server.requests[0])
        root = all_spans[0]
        self.assertEqual(root["name"], "ask")
        self.assertEqual([c["name"] for c in all_spans[1:]], ["嵌入", "重排", "生成"])
        for child in all_spans[1:]:
            self.assertEqual(child["traceId"], root["traceId"])
            self.assertEqual(child["parentSpanId"], root["spanId"])
        by_name = {c["name"]: self.attributes(c) for c in all_spans[1:]}
        gen = by_name["生成"]
        self.assertEqual(gen["langfuse.observation.type"], "generation")
        self.assertEqual(gen["gen_ai.request.model"], "qwen-flash")
        self.assertEqual(gen["gen_ai.usage.input_tokens"], "47")   # 88 - 41
        self.assertEqual(gen["gen_ai.usage.output_tokens"], "41")
        self.assertEqual(gen["gen_ai.usage.total_tokens"], "88")
        self.assertEqual(by_name["嵌入"]["gen_ai.request.model"], bailian.DEFAULT)
        self.assertEqual(by_name["嵌入"]["gen_ai.usage.input_tokens"], "12")  # 12 - 0
        self.assertEqual(by_name["嵌入"]["gen_ai.usage.output_tokens"], "0")
        self.assertEqual(by_name["嵌入"]["gen_ai.usage.total_tokens"], "12")
        self.assertEqual(by_name["重排"]["gen_ai.request.model"], bailian.RERANK)
        self.assertEqual(by_name["重排"]["gen_ai.usage.input_tokens"], "4")   # 7 - 3
        self.assertEqual(by_name["重排"]["gen_ai.usage.total_tokens"], "7")
        for child in all_spans[1:]:
            self.assertEqual(self.attributes(child)["langfuse.observation.type"], "generation")
        generated = all_spans[3]
        self.assertEqual(int(generated["endTimeUnixNano"]) - int(generated["startTimeUnixNano"]),
                         8_000_000)  # generate 阶段 8.0ms
        self.assertNotIn("langfuse.observation.input", by_name["生成"])  # 子观测不写内容，只写成本量

    def test_cached_or_missing_model_sends_no_child(self):
        """无模型或无本次用量（缓存命中）的阶段不产生子观测。"""
        t = PipelineTrace()
        t.stages.update({
            "embed": {"ms": 1.0, "model": bailian.DEFAULT, "cached": True, "usage": None},
            "rerank": {"ms": 3.0, "enabled": False},
            "generate": {"ms": 8.0, "model": bailian.CHAT, "cached": True, "usage": None}})
        thread = self.record(pipeline=t)
        self.assertIsNotNone(thread)
        thread.join(5)
        all_spans = self.spans(self.server.requests[0])
        self.assertEqual([c["name"] for c in all_spans], ["ask"])  # 只有根观测

    def test_synthesis_child_carries_usage(self):
        """流式问答的阶段二合成进成本子观测；泄露拦截同样记漏标记。"""
        t = PipelineTrace()
        t.stages.update({
            "generate": {"ms": 8.0, "model": bailian.CHAT, "cached": True, "usage": None},
            "synthesis": {"ms": 5.0, "model": bailian.CHAT, "cached": False,
                          "usage": {"total": 120, "output": 60}, "raw": "合成的原始文本"}})
        thread = self.record(pipeline=t)
        self.assertIsNotNone(thread)
        thread.join(5)
        path, body = self.server.requests[0]
        all_spans = self.spans((path, body))
        self.assertEqual([c["name"] for c in all_spans[1:]], ["合成"])
        synth = self.attributes(all_spans[1])
        self.assertEqual(synth["langfuse.observation.type"], "generation")
        self.assertEqual(synth["gen_ai.request.model"], bailian.CHAT)
        self.assertEqual(synth["gen_ai.usage.input_tokens"], "60")   # 120 - 60
        self.assertEqual(synth["gen_ai.usage.output_tokens"], "60")
        self.assertEqual(synth["gen_ai.usage.total_tokens"], "120")
        attrs = self.attributes(self.one_span((path, body)))
        self.assertEqual(attrs["langfuse.trace.metadata.usage_synthesis_total"], "120")
        self.assertEqual(attrs["langfuse.trace.metadata.usage_synthesis_output"], "60")
        self.assertNotIn("usage_generate_total", attrs)  # 缓存命中无用量
        self.assertNotIn("合成的原始文本", body.decode("utf-8"))  # raw 不进 payload

    def test_synthesis_leak_marks_metadata(self):
        t = PipelineTrace()
        t.stages.update({
            "generate": {"ms": 8.0, "model": bailian.CHAT, "cached": True},
            "synthesis": {"ms": 5.0, "model": bailian.CHAT, "cached": False,
                          "leak": {"hit": "返回JSON"}}})
        thread = self.record(pipeline=t)
        self.assertIsNotNone(thread)
        thread.join(5)
        attrs = self.attributes(self.one_span(self.server.requests[0]))
        self.assertEqual(attrs["langfuse.trace.metadata.leak_filtered"], "true")


class AskTracingTests(TracingEnv, unittest.TestCase):
    """/ask 端到端：埋点开启/关闭/端点故障下，答案不变且每次请求恰好一条 trace。"""

    def ask_pair(self):
        """返回（关闭埋点的对照响应, 开启埋点的响应），两次调用的其余条件完全一致。"""
        with unittest.mock.patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}):
            control = ask(Question(question=Q))
        traced = ask(Question(question=Q))
        return control, traced

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 88, 41))
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_success_sends_one_trace(self, *mocks):
        control, traced = self.ask_pair()
        self.assertEqual(traced["facts"], control["facts"])  # 埋点不改答案
        self.assertEqual(traced["message"], control["message"])
        self.assertNotIn("pipeline", traced)  # debug=false 响应结构与现状一致
        path, body = wait_request(self.server)
        self.assertEqual(len(self.server.requests), 1)  # 每次请求恰好一条 trace
        self.assertEqual(path, "/api/public/otel/v1/traces")
        attrs = self.attributes(self.one_span((path, body)))
        self.assertEqual(json.loads(attrs["langfuse.observation.input"]),
                         {"question": Q, "companies": ["600519"], "years": [2025]})
        output = json.loads(attrs["langfuse.observation.output"])
        self.assertEqual(output["message"], control["message"])
        self.assertEqual(output["facts"], [{"claim": CLAIM, "company": "贵州茅台",
                                            "year": 2025, "page": 41}])
        self.assertEqual(attrs["langfuse.trace.metadata.status"], "ok")
        self.assertEqual(attrs["langfuse.trace.metadata.index"], INDEX)
        self.assertEqual(attrs["langfuse.trace.metadata.candidates_facts"], "1")
        self.assertIn("langfuse.trace.metadata.stage_generate_ms", attrs)
        self.assertIn("langfuse.trace.metadata.usage_generate_total", attrs)
        self.assertIn("langfuse.trace.metadata.cached_rerank", attrs)
        # 子观测：三阶段各一条 GENERATION，模型名与 mock 用量（total=88, output=41）。
        all_spans = self.spans((path, body))
        root = all_spans[0]
        self.assertEqual([c["name"] for c in all_spans[1:]], ["嵌入", "重排", "生成"])
        by_name = {c["name"]: self.attributes(c) for c in all_spans[1:]}
        self.assertEqual(by_name["嵌入"]["gen_ai.request.model"], bailian.DEFAULT)
        self.assertEqual(by_name["重排"]["gen_ai.request.model"], bailian.RERANK)
        gen = by_name["生成"]
        self.assertEqual(gen["gen_ai.request.model"], bailian.CHAT)
        self.assertEqual(gen["langfuse.observation.type"], "generation")
        self.assertEqual(gen["gen_ai.usage.input_tokens"], "47")
        self.assertEqual(gen["gen_ai.usage.output_tokens"], "41")
        self.assertEqual(gen["gen_ai.usage.total_tokens"], "88")
        for child in all_spans[1:]:
            self.assertEqual(child["parentSpanId"], root["spanId"])
            self.assertEqual(child["traceId"], root["traceId"])

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 88, 41))
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_survives_endpoint_500(self, *mocks):
        self.server.code = 500
        control, traced = self.ask_pair()
        self.assertEqual(traced["facts"], control["facts"])
        self.assertEqual(traced["message"], control["message"])
        wait_request(self.server)

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 88, 41))
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_survives_slow_endpoint(self, *mocks):
        self.server.delay = 1.0
        with unittest.mock.patch.object(tracing, "_TIMEOUT", 0.3):
            control, traced = self.ask_pair()  # ask 不等待上报：先于超时返回
        self.assertEqual(traced["facts"], control["facts"])
        wait_request(self.server)  # 请求已到达，响应超时被弃

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_env_off_never_sends(self, *mocks):
        with unittest.mock.patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}):
            r = ask(Question(question=Q))
        self.assertTrue(r["facts"] and r["facts"][0]["claim"] == CLAIM)
        time.sleep(0.2)
        self.assertEqual(self.server.requests, [])

    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("上游故障"))
    @patch.object(bailian, "last_usage", return_value=("qwen-flash", "answer", 88, 41))
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_ask_upstream_error_still_traced(self, *mocks):
        with self.assertRaises(HTTPException) as ctx:
            ask(Question(question=Q))
        self.assertEqual(ctx.exception.status_code, 503)
        attrs = self.attributes(self.one_span(wait_request(self.server)))
        self.assertEqual(attrs["langfuse.trace.metadata.status"], "upstream_error")
        output = json.loads(attrs["langfuse.observation.output"])
        self.assertEqual(output["facts"], [])
        self.assertIn("暂不可用", output["message"])


if __name__ == "__main__":
    unittest.main()
