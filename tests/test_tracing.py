"""线上 /ask 埋点：payload 结构与隐私边界、配置降级告警、超时与 5xx 只记日志不影响问答。"""
import json
import os
import re
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from src.rag import tracing
from src.rag.pipeline_trace import PipelineTrace
from src.rag.search import PROMPT

Q = "贵州茅台2025年怎样处理酿酒副产物？"
CLAIM = "利用酿酒副产物开发可降解材料"
QUOTE = "酿酒副产物转化为可降解材料"
CHUNK_TEXT = "酿酒副产物转化为可降解材料。回收体系覆盖全部生产基地。"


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
            "scope": {"ms": 0.5, "companies": ["600519"], "years": [2025]},
            "embed": {"ms": 1.0, "model": "m", "cached": False, "usage": {"total": 12, "output": 0}},
            "recall": {"ms": 2.0, "total": 42, "candidates": [{"text": CHUNK_TEXT}]},
            "rerank": {"ms": 3.0, "enabled": True, "cached": False, "usage": {"total": 7, "output": 3},
                       "candidates": [{} for _ in range(20)]},
            "context": {"ms": 0.2, "blocks": [{"text": CHUNK_TEXT}], "tokens_estimate": 900},
            "prompt": {"ms": 0.1, "system": PROMPT, "user": "问题与片段"},
            "generate": {"ms": 8.0, "cached": True, "usage": None, "raw": "模型原始返回"},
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


if __name__ == "__main__":
    unittest.main()
