"""用本地隔离 HTTP 服务复现并验证同步器的 URL、payload 与幂等行为。"""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from src.rag.experiment import FROZEN


class FakeLangfuse(ThreadingHTTPServer):
    """最小可用的 4.91.0 公开接口替身：记录请求并按状态应答。"""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.datasets = {}
        self.items = []
        self.spans = []          # (traceId, spanId) 顺序记录
        self.scores = []         # (id, traceId, name)
        self.seen_scores = {}    # score id -> 出现次数
        self.auth = set()
        self.observations_polls = {}
        self.score_polls = {}

    def port(self):
        return self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload=None):
        body = json.dumps(payload or {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        size = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(size) or b"{}") if size else {}

    def do_GET(self):
        server = self.server
        server.auth.add(self.headers.get("Authorization", ""))
        url = urlparse(self.path)
        if url.path.startswith("/api/public/v2/datasets/"):
            name = url.path.rsplit("/", 1)[-1]
            self._send(200, {"id": server.datasets[name]}) if name in server.datasets \
                else self._send(404, {"detail": "not found"})
        elif url.path == "/api/public/v2/observations":
            trace = parse_qs(url.query).get("traceId", [""])[0]
            count = server.observations_polls.get(trace, 0)
            server.observations_polls[trace] = count + 1
            if count == 0:
                self._send(200, {"data": []})  # 首次轮询尚未摄取完成
            else:
                data = [{"id": span} for tid, span in server.spans if tid == trace]
                self._send(200, {"data": data})
        elif url.path == "/api/public/v3/scores":
            sid = parse_qs(url.query).get("id", [""])[0]
            count = server.score_polls.get(sid, 0)
            server.score_polls[sid] = count + 1
            if count == 0:
                self._send(200, {"data": []})
            else:
                self._send(200, {"data": [{"id": s[0]} for s in server.scores if s[0] == sid]})
        else:
            self._send(404)

    def do_POST(self):
        server = self.server
        server.auth.add(self.headers.get("Authorization", ""))
        url = urlparse(self.path)
        if url.path == "/api/public/v2/datasets":
            body = self._read()
            server.datasets[body["name"]] = "ds-1"
            self._send(200, {"id": "ds-1"})
        elif url.path == "/api/public/dataset-items":
            server.items.append(self._read())
            self._send(200, {"id": server.items[-1].get("id")})
        elif url.path == "/api/public/otel/v1/traces":
            for span in self._read()["resourceSpans"][0]["scopeSpans"][0]["spans"]:
                server.spans.append((span["traceId"], span["spanId"]))
            self._send(200, {})
        elif url.path == "/api/public/scores":
            body = self._read()
            if not isinstance(body, list):
                # 4.91.0 要求 CreateScoresRequest 为数组。
                return self._send(422, {"detail": "scores 必须是数组"})
            for score in body:
                server.scores.append((score["id"], score["traceId"], score["name"]))
                server.seen_scores[score["id"]] = server.seen_scores.get(score["id"], 0) + 1
            self._send(200, [])
        else:
            self._send(404)


def make_row(arm, sha, units=1):
    return dict(arm=arm, question_sha256=sha, units=units, tokens=30, retrieval_ms=3.0,
                expand_ms=2.0, scores={"recall@5": 1.0, "mrr": 0.5}, excluded=False)


def make_run(folder, stage, arms, complete=True, rows=None, old_style=False, generated=False,
             rescore_of=None):
    """构造实验目录。rescore_of 非空时生成 <原名>-rescore 校正版本目录。"""
    base = f"{stage}-{'1'*10}-{'2'*10}-{'3'*8}" + ("-qa" if generated else "")
    name = (base + "-rescore") if rescore_of else base
    run = dict(name=base, stage=stage, dataset_sha256="a" * 64, corpus_sha256="b" * 64,
               protocol_sha256=FROZEN, corpus=[], reports=1, complete=complete,
               blind=stage == "blind", generated=generated, summary={})
    if not old_style:
        run["arms"] = arms
    else:  # 旧版记录没有 arms，分组只能从 summary 核实
        run["summary"] = {arm: {} for arm in arms}
    if rescore_of:
        run["rescore"] = {"from": base, "mode": "citation"}
    dest = folder / "experiments" / name
    dest.mkdir(parents=True, exist_ok=True)
    for arm in arms:
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n"
                       for r in (rows or [make_row(arm, "c" * 64)]))
        (dest / f"{arm}.jsonl").write_text(text, encoding="utf-8")
    (dest / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return name


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeLangfuse()
        # Windows 上必须先退出 serve_forever 再关闭监听 socket，否则 select
        # 会在已关闭的句柄上报错。addCleanup 按注册的逆序执行。
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        patches = [unittest.mock.patch.dict(os.environ, {
            "LANGFUSE_PUBLIC_KEY": "pk-unit", "LANGFUSE_SECRET_KEY": "sk-unit",
            "LANGFUSE_HOST": f"http://127.0.0.1:{self.server.port()}"}),
            unittest.mock.patch("src.rag.langfuse_sync.CACHE", self.cache)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def sync(self, name):
        from src.rag.langfuse_sync import sync
        return sync(name)

    def test_missing_credentials_keep_local_without_request(self):
        os.environ.pop("LANGFUSE_PUBLIC_KEY")
        os.environ.pop("LANGFUSE_SECRET_KEY")
        name = make_run(self.cache, "baseline", ["baseline"])
        with self.assertRaisesRegex(ValueError, "保留本地结果"):
            self.sync(name)
        self.assertEqual(len(self.server.spans), 0)

    def test_invalid_host_rejected_before_request(self):
        os.environ["LANGFUSE_HOST"] = "https://example.com/path/"
        name = make_run(self.cache, "baseline", ["baseline"])
        with self.assertRaisesRegex(ValueError, "LANGFUSE_HOST"):
            self.sync(name)
        self.assertEqual(len(self.server.spans), 0)
        self.assertFalse(any("example.com" in a for a in self.server.auth))

    def test_partial_and_excluded_and_arm_mismatch_rejected(self):
        name = make_run(self.cache, "dev", ["A", "B"], complete=False)
        with self.assertRaisesRegex(ValueError, "语料完备"):
            self.sync(name)
        name = make_run(self.cache, "dev", ["A", "B"],
                        rows=[dict(make_row("A", "c" * 64), excluded=True),
                              make_row("B", "c" * 64)])
        with self.assertRaisesRegex(ValueError, "排除题"):
            self.sync(name)
        name = make_run(self.cache, "baseline", ["baseline"],
                        rows=[dict(make_row("baseline", "c" * 64), arm="A")])
        with self.assertRaisesRegex(ValueError, "无效实验行"):
            self.sync(name)
        self.assertEqual(len(self.server.spans), 0)

    def test_legacy_run_json_without_arms_uses_summary(self):
        name = make_run(self.cache, "dev", ["A", "B"], old_style=True, generated=True)
        self.sync(name)
        self.assertEqual(len(self.server.spans), 2)
        self.assertEqual(len(self.server.items), 1)

    def test_missing_group_or_file_rejected(self):
        # summary 只登记了 A（缺组），按现有规则不得视为完整实验。
        name = make_run(self.cache, "dev", ["A"], old_style=True)
        with self.assertRaisesRegex(ValueError, "分组与名称不一致"):
            self.sync(name)
        # run.json 声明两组但缺少逐题文件。
        name = make_run(self.cache, "dev", ["A", "B"])
        (self.cache / "experiments" / name / "B.jsonl").unlink()
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.sync(name)
        # 连 summary 分组都没有的更旧记录。
        name = make_run(self.cache, "dev", ["A", "B"], old_style=True)
        run_path = self.cache / "experiments" / name / "run.json"
        run = json.loads(run_path.read_text(encoding="utf-8"))
        run.pop("summary")
        run_path.write_text(json.dumps(run), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "缺少分组"):
            self.sync(name)
        self.assertEqual(len(self.server.spans), 0)

    def test_baseline_synced_with_array_scores_then_rerun_skips_confirmed(self):
        name = make_run(self.cache, "baseline", ["baseline"],
                        rows=[make_row("baseline", "c" * 64), make_row("baseline", "d" * 64)])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.sync(name)
        self.assertEqual(len(self.server.spans), 2)
        self.assertEqual(len(self.server.items), 2)
        self.assertTrue(self.server.scores)  # 全部为数值数组提交
        self.assertEqual(len(self.server.seen_scores), 10)  # 2 行 × 5 个指标
        out = buf.getvalue()
        self.assertIn("span 新增发送 2 条，跳过服务端已确认 0 条，回读确认 2/2 条", out)
        self.assertIn("得分回读确认 10/10", out)
        trace_first = {s for s, _ in self.server.spans}
        self.assertEqual(len(trace_first), 2)
        otel_after_first = len(self.server.spans)
        ids_after_first = set(self.server.seen_scores)
        # 第二次：span 已确认则跳过写入，分数按同一 ID 覆盖补齐，不产生新身份。
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.sync(name)
        self.assertEqual(len(self.server.spans), otel_after_first)
        self.assertEqual(len(self.server.items), 2)
        self.assertEqual(set(self.server.seen_scores), ids_after_first)
        self.assertTrue(all(v == 2 for v in self.server.seen_scores.values()))
        out = buf.getvalue()
        self.assertIn("跳过服务端已确认 2 条", out)
        self.assertIn("得分回读确认 10/10", out)

    def test_dev_ab_synced_once_per_arm(self):
        name = make_run(self.cache, "dev", ["A", "B"])
        self.sync(name)
        # 同一问题两臂各一条 trace；数据集条目只在首臂登记一次。
        self.assertEqual(len(self.server.spans), 2)
        self.assertEqual(len(self.server.items), 1)
        self.assertTrue(any(a.startswith('Basic ') for a in self.server.auth))

    def test_rescore_version_syncs_with_original_identity(self):
        original = make_run(self.cache, "dev", ["A", "B"])
        self.sync(original)
        spans_before = list(self.server.spans)
        # 校正版本：目录名带 -rescore，run.name 仍是原名，身份与分数 ID 一致。
        rescored = make_run(self.cache, "dev", ["A", "B"], rescore_of=True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.sync(rescored)
        # 服务端没有新增 span：校正值按同一 trace/score ID 覆盖。
        self.assertEqual(self.server.spans, spans_before)
        self.assertIn("跳过服务端已确认 2 条", buf.getvalue())
        # 来源标记错误或目录身份不符必须拒绝。
        self.cache.joinpath("experiments", rescored, "run.json").write_text(
            json.dumps(dict(name=original, stage="dev", dataset_sha256="a" * 64,
                            corpus_sha256="b" * 64, protocol_sha256=FROZEN, corpus=[],
                            reports=1, complete=True, blind=False, generated=False,
                            arms=["A", "B"], summary={}, rescore={"from": "其他实验",
                                                                  "mode": "citation"})),
            encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "来源与目录不一致"):
            self.sync(rescored)
        # 原始评分目录仍在时，重新同步原始版本会把旧平铺分覆盖回去，必须拒绝。
        with self.assertRaisesRegex(ValueError, "-rescore"):
            self.sync(original)


if __name__ == "__main__":
    unittest.main()
