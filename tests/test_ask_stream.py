"""POST /api/ask/stream：SSE 事件序列与格式、两阶段生成、泄露切断、缓存回放与断连中止。

合成调用 generate_stream 本身（流解析/缓存/中断清理）由 test_generate_stream.py
覆盖；/api/ask 旧接口回归由 test_api_pipeline 保证（此处仅补「旧接口不触发合成」对照）。
"""
import asyncio
import contextlib
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from src.rag import api, bailian, routing
from src.rag.api import Question
from src.rag.search import EMPTY

from test_api_pipeline import FACT, ROWS, Q
from test_pipeline_trace import fake_search

SYNTH_CHUNKS = ("贵州茅台2025年将酿酒副产物转化为可降解包装材料[1]，",
                "相关措施覆盖主要生产基地，[1]",
                "并逐步推广到全部产线。")
SYNTH_FULL = "".join(SYNTH_CHUNKS)
SYNTH_USAGE = {"total": 120, "output": 60}


def fake_generate_stream(messages, on_delta, timeout=None):
    for chunk in SYNTH_CHUNKS:
        on_delta(chunk)
    return SYNTH_FULL, SYNTH_USAGE, False


def cached_generate_stream(messages, on_delta, timeout=None):
    return SYNTH_FULL, None, True  # 缓存命中：不发起回调，由调用方整段回放


def leaky_generate_stream(messages, on_delta, timeout=None):
    # 第二段携带 facts 提示词指纹：缓冲滞后扫描必须在其完整到达时切断
    for chunk in ("贵州茅台2025年将酿酒副产物转化为可降解包装材料，措施覆盖主要生产基地。",
                  "需要说明的是，系统要求返回JSON对象格式的结论。",
                  "补充内容不会发出。"):
        on_delta(chunk)
    return "", SYNTH_USAGE, False


def slow_generate_stream(holder, messages, on_delta, timeout=None):
    """慢速流：用于断连用例。上游响应对象可关闭，关闭行为记录进 holder。"""
    closed = []
    holder["closed"] = closed

    class Upstream:
        def close(self):
            closed.append(True)

    upstream = Upstream()
    try:
        for chunk in ("甲", "乙", "丙", "丁", "戊"):
            time.sleep(0.03)
            on_delta(chunk)
        return "甲乙丙丁戊", SYNTH_USAGE, False
    finally:
        upstream.close()


def parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        event, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                data = line[6:]
        if event:
            events.append((event, json.loads(data) if data else None))
    return events


class StreamHarness(unittest.IsolatedAsyncioTestCase):
    """共享基座：关闭分解的环境 + 与 test_api_pipeline 一致的检索/生成替身。"""

    def patches(self, side_effect=fake_generate_stream, generate=None):
        return [
            patch("src.rag.api.Search", return_value=fake_search(**ROWS)),
            patch.object(bailian, "rerank", return_value=[0]),
            patch.object(bailian, "last_response",
                         return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}}),
            patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0)),
            patch.object(bailian, "generate", side_effect=generate if generate is not None
                         else [{"facts": [FACT]}]),
            patch.object(bailian, "generate_stream", side_effect=side_effect),
            patch.object(bailian, "queries", return_value=["[0.1]"]),
        ]

    async def collect(self, body, side_effect=fake_generate_stream, generate=None):
        """经 httpx 流式请求 SSE 端点，返回（事件列表, 响应头）。"""
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"}):
            with contextlib.ExitStack() as stack:
                for p in self.patches(side_effect, generate):
                    stack.enter_context(p)
                transport = ASGITransport(app=api.app)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    async with client.stream("POST", "/ask/stream", json=body) as r:
                        headers = dict(r.headers)
                        text = ""
                        async for chunk in r.aiter_text():
                            text += chunk
        return parse_sse(text), headers


class AskStreamEventTests(StreamHarness):
    async def test_event_sequence_and_format(self):
        events, headers = await self.collect({"question": Q})
        self.assertTrue(headers["content-type"].startswith("text/event-stream"))
        kinds = [kind for kind, _ in events]
        self.assertEqual(kinds, ["stage", "stage", "stage", "stage", "stage", "stage", "stage",
                                 "citations", "delta", "delta", "delta", "delta", "done"])
        stages = [data for kind, data in events if kind == "stage"]
        self.assertEqual([s["stage"] for s in stages],
                         ["routing", "scope", "metrics_lookup", "decompose", "recall", "rerank", "context"])
        self.assertIn("ms", stages[0])
        self.assertEqual(stages[3], {"stage": "decompose", "skipped": True})  # 环境关闭分解
        facts = events[7][1]["facts"]
        self.assertEqual(facts[0]["claim"], FACT["claim"])
        self.assertEqual(set(facts[0]), {"id", "code", "name", "year", "title", "pages",
                                         "page", "section", "claim", "quote"})
        deltas = [data["text"] for kind, data in events if kind == "delta"]
        self.assertEqual("".join(deltas), SYNTH_FULL)  # 增量按序完整拼出（含 flush 尾段）
        done = events[-1][1]
        self.assertGreater(done["ms"], 0)
        self.assertEqual(done["usage"], SYNTH_USAGE)
        self.assertEqual(done["message"], "")

    async def test_debug_done_carries_pipeline_with_synthesis(self):
        events, _ = await self.collect({"question": Q, "debug": True})
        stages = events[-1][1]["pipeline"]["stages"]
        self.assertEqual(set(stages), {"routing", "metrics_lookup", "scope", "embed", "recall",
                                       "rerank", "context", "prompt", "generate", "verify", "synthesis"})
        self.assertEqual(stages["synthesis"]["model"], bailian.CHAT)
        self.assertFalse(stages["synthesis"]["cached"])
        self.assertEqual(stages["synthesis"]["usage"], SYNTH_USAGE)
        self.assertEqual(stages["synthesis"]["raw"], SYNTH_FULL)

    async def test_routed_meta_answers_without_citations_or_deltas(self):
        events, _ = await self.collect({"question": "你好"})
        self.assertEqual([kind for kind, _ in events], ["stage", "done"])
        self.assertEqual(events[0][1]["stage"], "routing")
        done = events[1][1]
        self.assertIn("您好", done["message"])
        self.assertIsNone(done["usage"])

    async def test_empty_recall_notifies_via_done_message(self):
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"}):
            with contextlib.ExitStack() as stack:
                for p in [patch("src.rag.api.Search", return_value=fake_search(
                        bm25=[], dense=[], chunks=[], pages=[])),
                        patch.object(bailian, "queries", return_value=["[0.1]"])]:
                    stack.enter_context(p)
                transport = ASGITransport(app=api.app)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    async with client.stream("POST", "/ask/stream",
                                             json={"question": Q}) as r:
                        text = ""
                        async for chunk in r.aiter_text():
                            text += chunk
        events = parse_sse(text)
        kinds = [kind for kind, _ in events]
        self.assertEqual(kinds, ["stage", "stage", "stage", "stage", "stage", "done"])
        self.assertEqual([d["stage"] for kind, d in events if kind == "stage"],
                         ["routing", "scope", "metrics_lookup", "decompose", "recall"])
        self.assertEqual(events[-1][1]["message"], EMPTY)

    async def test_too_many_combos_reports_error_event(self):
        events, _ = await self.collect({"question": "很多公司",
                                   "companies": ["贵州茅台", "格力电器", "金风科技"],
                                   "years": [2022, 2023, 2024, 2025]})
        self.assertEqual([kind for kind, _ in events], ["stage", "stage", "error"])
        self.assertIn("请缩小范围", events[-1][1]["message"])

    async def test_busy_reports_error_event(self):
        acquired = []
        for _ in range(4):
            acquired.append(api.slots.acquire(blocking=False))
        try:
            events, _ = await self.collect({"question": Q})
        finally:
            for _ in acquired:
                api.slots.release()
        self.assertEqual([kind for kind, _ in events], ["stage", "stage", "error"])
        self.assertIn("当前查询较多", events[-1][1]["message"])

    async def test_upstream_failure_reports_error_event(self):
        events, _ = await self.collect({"question": Q},
                                  generate=bailian.ServiceError("上游故障"))
        self.assertEqual([kind for kind, _ in events],
                         ["stage", "stage", "stage", "stage", "stage", "stage", "stage", "error"])
        self.assertIn("暂不可用", events[-1][1]["message"])

    async def test_leaky_synthesis_cut_with_safe_reply(self):
        events, _ = await self.collect({"question": Q, "debug": True},
                                  side_effect=leaky_generate_stream)
        kinds = [kind for kind, _ in events]
        self.assertIn("delta", kinds)  # 指纹前已有干净增量放行
        leaked = [d["text"] for kind, d in events if kind == "delta"]
        self.assertTrue(leaked)
        for text in leaked:
            self.assertNotIn("返回JSON", text)  # 指纹及其后内容均未放行
        self.assertEqual(kinds[-1], "done")
        done = events[-1][1]
        self.assertTrue(done["replaced"])
        self.assertEqual(done["message"], routing.REPLY_LEAK)
        self.assertEqual(done["pipeline"]["stages"]["synthesis"]["leak"], {"hit": "返回JSON"})

    async def test_cache_hit_replays_full_text_as_single_delta(self):
        events, _ = await self.collect({"question": Q}, side_effect=cached_generate_stream)
        deltas = [d["text"] for kind, d in events if kind == "delta"]
        self.assertEqual(deltas, [SYNTH_FULL])  # 一次性回放
        self.assertEqual(events[-1][1]["usage"], None)


class AskStreamDisconnectTests(StreamHarness):
    async def test_client_disconnect_aborts_upstream_and_stops_stream(self):
        holder = {}

        def side_effect(messages, on_delta, timeout=None):
            return slow_generate_stream(holder, messages, on_delta, timeout)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "POST", "path": "/ask/stream", "raw_path": b"/ask/stream",
                 "query_string": b"", "headers": [], "scheme": "http",
                 "client": ("test", 0), "server": ("test", 80), "root_path": ""}
        pending = [{"type": "http.request", "body": json.dumps({"question": Q}).encode(),
                    "more_body": False}]

        async def receive():
            if pending:
                return pending.pop(0)
            await asyncio.sleep(3600)  # 断连信号由测试按需注入
            return {"type": "http.disconnect"}

        request = Request(scope, receive)
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"}):
            with contextlib.ExitStack() as stack:
                for p in self.patches(side_effect):
                    stack.enter_context(p)
                response = await api.ask_stream(Question(question=Q), request)
                events = []
                gen = response.body_iterator
                try:
                    while True:
                        chunk = await asyncio.wait_for(gen.__anext__(), timeout=5)
                        events.append(chunk)
                        if chunk.startswith("event: citations"):
                            pending.append({"type": "http.disconnect"})  # 注入客户端断连
                except StopAsyncIteration:
                    pass
        self.assertTrue(any(e.startswith("event: citations") for e in events))
        self.assertFalse(any(e.startswith("event: done") for e in events))  # 断连后不再发终态
        for _ in range(50):
            if holder.get("closed"):
                break
            await asyncio.sleep(0.05)
        self.assertTrue(holder.get("closed"), "上游响应应被关闭")  # 取消中止上游


class AskStreamWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_records_cancelled_trace_without_consumer(self):
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"}):
            with contextlib.ExitStack() as stack:
                record = stack.enter_context(patch("src.rag.api.tracing.record"))
                for p in [patch.object(bailian, "queries"), patch.object(bailian, "generate"),
                          patch.object(bailian, "rerank"), patch("src.rag.api.Search")]:
                    stack.enter_context(p)
                loop = asyncio.get_running_loop()
                queue = asyncio.Queue()
                cancelled = threading.Event()
                cancelled.set()  # 一开始就取消：管线首个 stage 上报即中止
                await asyncio.to_thread(
                    api._stream_worker, Question(question=Q),
                    lambda item: loop.call_soon_threadsafe(queue.put_nowait, item), cancelled)
                self.assertEqual(record.call_args.kwargs["status"], "cancelled")


class OldAskStaysUnchangedTests(unittest.TestCase):
    @patch.object(bailian, "generate_stream")
    @patch.object(bailian, "queries", return_value=["[0.1]"])
    @patch.object(bailian, "generate", return_value={"facts": [FACT]})
    @patch.object(bailian, "last_usage", return_value=("qwen3-rerank", "rerank", 10, 0))
    @patch.object(bailian, "last_response",
                  return_value={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}})
    @patch.object(bailian, "rerank", return_value=[0])
    @patch("src.rag.api.Search", return_value=fake_search(**ROWS))
    def test_json_ask_never_synthesizes(self, search, rerank, last_response, last_usage,
                                        generate, queries, generate_stream):
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"}):
            r = api.ask(Question(question=Q, debug=True))
        generate_stream.assert_not_called()  # 旧接口不触发阶段二
        self.assertNotIn("synthesis", r["pipeline"]["stages"])
        self.assertEqual(r["message"], "")


if __name__ == "__main__":
    unittest.main()
