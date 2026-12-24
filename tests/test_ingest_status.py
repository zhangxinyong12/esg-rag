"""解析进度：管线快照构建（build_status）与 /admin/ingest-status 端点（权限+形状）。"""
import importlib.util
import json
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException

from src.rag.api import authorized, chunk_body, ingest_status, report_chunks

SPEC = importlib.util.spec_from_file_location(
    "annual_pipeline", Path(__file__).resolve().parents[1] / "scripts/annual/pipeline.py")
annual_pipeline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(annual_pipeline)


def unit(rid, aid, pages, full):
    return dict(announcement_id=aid, report_id=rid, code="600233", name="圆通速递",
                year=int(rid[-4:]), offset=0, path="p.pdf", sha256=aid,
                pages=pages, disclosed=2025, title="圆通速递年度报告",
                url="", full_path="f.pdf", full_sha="s", full_pages=full)


class BuildStatusTests(unittest.TestCase):
    def test_status_and_queue_counts(self):
        units = [unit("2057002020", "20570020201", 200, 288),
                 unit("2057002020", "20570020202", 88, 288),
                 unit("6002332024", "12233742171", 200, 301)]
        tmp = Path(__file__).parent / ".tmp-batches"
        tmp.mkdir(exist_ok=True)
        (tmp / "20570020201.json").write_text(json.dumps({"batch": "b1", "ids": ["20570020201"]}),
                                               encoding="utf-8")
        (tmp / "20570020202.json").write_text(json.dumps({"batch": "b2", "ids": ["20570020202"],
                                                          "failed": True}), encoding="utf-8")
        try:
            probe = lambda u: u["announcement_id"] == "20570020201"  # noqa: E731
            snap = annual_pipeline.build_status(units, ingested_ids={"6002332024"},
                                                batches_dir=tmp, probe=probe)
        finally:
            (tmp / "20570020201.json").unlink()
            (tmp / "20570020202.json").unlink()
            tmp.rmdir()
        by_rid = {r["rid"]: r for r in snap["reports"]}
        self.assertEqual(by_rid["6002332024"]["status"], "已入库")
        self.assertEqual(by_rid["2057002020"]["status"], "解析中")
        self.assertEqual(by_rid["2057002020"]["published"], 1)
        self.assertEqual(by_rid["2057002020"]["failed"], 1)
        self.assertEqual(by_rid["2057002020"]["submitted"], 2)
        q = snap["queue"]
        self.assertEqual((q["submitted"], q["done"], q["failed"], q["parsing"]),
                         (2, 1, 1, 0))


class LoadReportsTests(unittest.TestCase):
    def test_deleted_registry_entries_skipped(self):
        # 删除流程标 deleted 并移走 PDF 后，register 扫描不得重新注册该报告。
        tmp = Path(__file__).parent / ".tmp-registry"
        tmp.mkdir(exist_ok=True)
        reg = {
            "600233-2024": dict(code="600233", name="圆通速递", year=2024,
                                file="manual/x.pdf", sha256="a", pages=1),
            "999999-2026": dict(code="999999", name="验收测试公司", year=2026,
                                file="manual/gone.pdf", sha256="b", pages=1,
                                deleted=True),
        }
        (tmp / "annual-registry.json").write_text(json.dumps(reg, ensure_ascii=False),
                                                  encoding="utf-8")
        try:
            with patch.object(annual_pipeline, "DATA", tmp):
                reports = annual_pipeline.load_reports()
        finally:
            (tmp / "annual-registry.json").unlink()
            tmp.rmdir()
        self.assertEqual([r["rid"] for r in reports], ["6002332024"])


class IngestStatusEndpointTests(unittest.TestCase):
    def _snapshot(self, path: Path):
        path.write_text(json.dumps(dict(
            reports=[dict(rid="1223374217", code="600233", year=2024, title="T",
                          pages_est=301, parts=2, submitted=2, published=2, failed=0,
                          status="已提交")],
            queue=dict(submitted=2, parsing=0, done=2, failed=0, deferred=0),
            heartbeat=time.time(), updated_at="2026-12-24T16:00:00+08:00",
        ), ensure_ascii=False), encoding="utf-8")

    def test_unauthorized_rejected(self):
        request = Mock(cookies={})
        with patch("src.rag.api.connect"), patch("src.rag.admin.valid", return_value=False):
            with self.assertRaises(HTTPException) as ctx:
                next(authorized(request))
        self.assertEqual(ctx.exception.status_code, 401)

    def test_snapshot_shape_with_live_counts(self):
        tmp = Path(__file__).parent / ".tmp-status"
        snapdir = tmp / "data/raw/annual"
        snapdir.mkdir(parents=True, exist_ok=True)
        self._snapshot(snapdir / "ingest-status.json")
        try:
            fake_db = Mock()
            fake_db.execute.return_value.fetchall.return_value = [("1223374217", 301, 621)]
            with patch("src.rag.api.ROOT", tmp):
                r = ingest_status(fake_db)
        finally:
            (snapdir / "ingest-status.json").unlink()
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertTrue(r["service"]["running"])
        self.assertEqual(r["queue"]["done"], 2)
        row = r["reports"][0]
        self.assertEqual((row["pages_done"], row["chunks"], row["progress"]), (301, 621, 1.0))
        self.assertEqual(row["status"], "已提交")


BODY_LONG = "段落起始。" + "切片正文内容，用于验证截断。" * 10  # 远超 120 字
BODY_SHORT = "短正文"


def chunk_db(rows):
    """按 SQL 特征路由的 chunks 替身：单行查询（全文）与列表查询。"""
    db = Mock()

    def execute(sql, params=None):
        m = Mock()
        if "WHERE id=%s" in sql:
            hit = next((r for r in rows if r[0] == params[0] and r[1] == params[1]), None)
            m.fetchone.return_value = hit  # 全文查询：5 列（含 report_id）
            return m
        m.fetchall.return_value = [(r[0], r[2], r[3], r[4]) for r in rows
                                   if r[1] == params[0]]  # 列表查询：4 列（无 report_id）
        return m

    db.execute.side_effect = execute
    return db


class ChunksEndpointTests(unittest.TestCase):
    ROWS = [(1223374217000000, "1223374217", 8, "主要财务指标", BODY_LONG),
            (1223374217000001, "1223374217", 116, "合并利润表", BODY_SHORT)]

    def test_summary_and_preview_truncation(self):
        r = report_chunks("1223374217", db=chunk_db(self.ROWS))
        self.assertEqual(r["total_chunks"], 2)
        self.assertEqual(r["total_chars"], len(BODY_LONG) + len(BODY_SHORT))
        self.assertEqual(r["pages_covered"], 2)
        self.assertEqual(r["max_chars"], len(BODY_LONG))
        self.assertEqual(r["min_chars"], len(BODY_SHORT))
        self.assertEqual(r["avg_chars"], round((len(BODY_LONG) + len(BODY_SHORT)) / 2, 1))
        first = r["chunks"][0]
        self.assertEqual(first["chars"], len(BODY_LONG))
        self.assertEqual(first["preview"], BODY_LONG[:120])
        self.assertNotIn("body", first)

    def test_chunk_id_returns_full_body(self):
        r = chunk_body("1223374217", 1223374217000001, db=chunk_db(self.ROWS))
        self.assertEqual(r["body"], BODY_SHORT)

    def test_missing_chunk_404(self):
        with self.assertRaises(HTTPException) as ctx:
            chunk_body("1223374217", 1, db=chunk_db(self.ROWS))
        self.assertEqual(ctx.exception.status_code, 404)

    def test_no_chunks_404(self):
        with self.assertRaises(HTTPException) as ctx:
            report_chunks("2057002023", db=chunk_db([]))
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
