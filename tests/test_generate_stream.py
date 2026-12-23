"""bailian.generate_stream：流式合成调用的流解析、缓存回放、离线守卫与中断清理。

与 test_ask_stream.py 的分工：本文件只测合成调用本身（mock 上游 HTTP 与缓存库），
SSE 端点行为（含缓存回放的事件序列）由 test_ask_stream.py 覆盖。
"""
import unittest
from unittest.mock import MagicMock, patch

from src.rag import bailian

from test_pipeline_trace import Rows


class Abort(Exception):
    """回调中止哨兵：generate_stream 的契约是任意异常都关闭上游并原样上抛。"""

STREAM_LINES = [
    b'data: {"choices":[{"delta":{"role":"assistant","content":""}}],"model":"qwen-flash"}',
    'data: {"choices":[{"delta":{"content":"贵州茅台"}}]}'.encode("utf-8"),
    b"",
    'data: {"choices":[{"delta":{"content":"2025 年推进循环利用[1]。"}}]}'.encode("utf-8"),
    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"total_tokens":120,"completion_tokens":60}}',
    b"data: [DONE]",
]


class GenerateStreamTests(unittest.TestCase):
    """bailian.generate_stream：流解析、缓存回放、离线守卫与中断清理。"""

    def fake_db(self, cache_row=None):
        db, inserts = MagicMock(), []

        def execute(sql, params=None):
            inserts.append((sql, params))
            if "SELECT payload" in sql:
                return Rows([(cache_row,)] if cache_row else [])
            return Rows()

        db.execute = execute
        db.__enter__.return_value = db  # with connect() as db 须返回同一实例
        return db, inserts

    def fake_response(self, lines, status=200):
        resp = MagicMock()
        resp.status_code = status
        resp.iter_lines = lambda **kwargs: iter(lines)
        resp.close = MagicMock()
        return resp

    @patch.object(bailian, "client")
    @patch.object(bailian, "connect")
    def test_stream_parses_deltas_usage_and_caches(self, connect, client):
        db, inserts = self.fake_db()
        connect.return_value = db
        resp = self.fake_response(STREAM_LINES)
        client.return_value.post.return_value = resp
        seen = []
        text, usage, cached = bailian.generate_stream([{"role": "user", "content": "问题"}],
                                                      seen.append)
        self.assertEqual(seen, ["贵州茅台", "2025 年推进循环利用[1]。"])
        self.assertEqual(text, "".join(seen))
        self.assertEqual(usage, {"total": 120, "output": 60})
        self.assertFalse(cached)
        resp.close.assert_called()
        purposes = [params[1] for sql, params in inserts
                    if "INSERT INTO rag.usage_log" in sql]
        self.assertEqual(purposes, ["synthesis"])
        self.assertTrue(any("INSERT INTO rag.model_cache" in sql for sql, _ in inserts))

    @patch.object(bailian, "client")
    @patch.object(bailian, "connect")
    def test_cache_hit_replays_once_without_http(self, connect, client):
        db, inserts = self.fake_db(cache_row={"text": "已缓存的完整回答[1]。"})
        connect.return_value = db
        seen = []
        text, usage, cached = bailian.generate_stream([{"role": "user", "content": "问题"}],
                                                      seen.append)
        self.assertEqual(seen, [])  # 缓存命中不发起回调：回放由调用方整段扫描后发布
        self.assertEqual((text, usage, cached), ("已缓存的完整回答[1]。", None, True))
        client.assert_not_called()
        self.assertEqual([sql for sql, _ in inserts if "usage_log" in sql], [])

    @patch.object(bailian, "client")
    @patch.object(bailian, "connect")
    def test_offline_mode_requires_cache(self, connect, client):
        db, _ = self.fake_db()
        connect.return_value = db
        with patch.dict("os.environ", {"ESG_OFFLINE": "1"}):
            with self.assertRaises(bailian.ServiceError):
                bailian.generate_stream([{"role": "user", "content": "问题"}], lambda t: None)
        client.assert_not_called()

    @patch.object(bailian, "client")
    @patch.object(bailian, "connect")
    def test_midstream_callback_abort_closes_response_without_cache(self, connect, client):
        db, inserts = self.fake_db()
        connect.return_value = db
        resp = self.fake_response(STREAM_LINES)
        client.return_value.post.return_value = resp
        count = {"n": 0}

        def on_delta(_text):
            count["n"] += 1
            if count["n"] == 2:
                raise Abort()

        with self.assertRaises(Abort):
            bailian.generate_stream([{"role": "user", "content": "问题"}], on_delta)
        resp.close.assert_called()
        self.assertEqual([sql for sql, _ in inserts if "INSERT INTO rag.model_cache" in sql], [])
        self.assertEqual([sql for sql, _ in inserts if "usage_log" in sql], [])

    @patch.object(bailian, "client")
    @patch.object(bailian, "connect")
    def test_malformed_line_raises_service_error(self, connect, client):
        db, _ = self.fake_db()
        connect.return_value = db
        client.return_value.post.return_value = self.fake_response(
            ['data: {"choices":[{"delta":{"content":"开头"}}]}'.encode("utf-8"),
             b"data: {broken"])
        with self.assertRaises(bailian.ServiceError):
            bailian.generate_stream([{"role": "user", "content": "问题"}], lambda t: None)


if __name__ == "__main__":
    unittest.main()
