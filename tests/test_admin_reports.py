"""文档管理端点：上传（multipart 边界）、删除级联、metadata 编辑、解析中禁删。"""
import hashlib
import io
import json
import shutil
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException

from src.rag.api import Change, DeleteBody, delete_report, update, upload_report

# 最小可解析 PDF（pdfium 容忍松散 xref）：单页空白。
MIN_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj
trailer<</Root 1 0 R>>
%%EOF"""


class FakeDb:
    def __init__(self, select_row=None):
        self.select_row = select_row
        self.executed = []

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=None):
        sql = sql.strip()
        self.executed.append((sql, params))
        row = Mock()
        row.fetchone.return_value = self.select_row
        return row


class TempRoot:
    def __init__(self, base: Path):
        self.base = base
        (base / "data/raw/annual/manual").mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        self.patches = (patch("src.rag.api.ROOT", self.base),
                        patch("src.rag.api.connect", Mock()))
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.base, ignore_errors=True)


def upload_file(data=MIN_PDF, content_type="application/pdf"):
    f = Mock()
    f.content_type = content_type
    f.file = io.BytesIO(data)
    return f


class UploadTests(unittest.TestCase):
    def test_upload_writes_pdf_registry_and_row(self):
        tmp = Path(__file__).parent / ".tmp-admin-reports"
        with TempRoot(tmp):
            db = FakeDb()
            r = upload_report(upload_file(), "600233", "圆通速递", 2024, "圆通 2024 年报", db=db)
            self.assertEqual(r["status"], "待解析")
            pdf = tmp / "data/raw/annual/manual/600233-2024-manual.pdf"
            self.assertTrue(pdf.is_file())
            reg = json.loads((tmp / "data/raw/annual/annual-registry.json")
                             .read_text(encoding="utf-8"))
            self.assertEqual(reg["600233-2024"]["file"], "manual/600233-2024-manual.pdf")
            self.assertEqual(reg["600233-2024"]["source"], "manual")
            insert = db.executed[1][0]
            self.assertIn("INSERT INTO reports", insert)

    def test_non_pdf_rejected(self):
        tmp = Path(__file__).parent / ".tmp-admin-reports2"
        with TempRoot(tmp):
            for f in (upload_file(content_type="text/plain"),
                      upload_file(b"NOT-PDF-HEADER")):
                with self.assertRaises(HTTPException) as ctx:
                    upload_report(f, "600233", "圆通速递", 2024, "T", db=FakeDb())
                self.assertEqual(ctx.exception.status_code, 415)

    def test_field_validation(self):
        tmp = Path(__file__).parent / ".tmp-admin-reports3"
        with TempRoot(tmp):
            for args in (("60023", "圆通速递", 2024, "T"),          # 代码非 6 位
                         ("600233", "圆通速递", 2019, "T"),          # 年度越界
                         ("600233", "", 2024, "T")):                 # 公司名空
                with self.assertRaises(HTTPException) as ctx:
                    upload_report(upload_file(), *args, db=FakeDb())
                self.assertEqual(ctx.exception.status_code, 422)

    def test_duplicate_report_409(self):
        tmp = Path(__file__).parent / ".tmp-admin-reports4"
        with TempRoot(tmp):
            db = FakeDb(select_row=("6002332024",))
            with self.assertRaises(HTTPException) as ctx:
                upload_report(upload_file(), "600233", "圆通速递", 2024, "T", db=db)
            self.assertEqual(ctx.exception.status_code, 409)


class DeleteTests(unittest.TestCase):
    def test_delete_cascades_and_trashes_pdf(self):
        tmp = Path(__file__).parent / ".tmp-admin-delete"
        with TempRoot(tmp):
            pdf = tmp / "data/raw/annual/manual/600233-2024-manual.pdf"
            pdf.write_bytes(MIN_PDF)
            reg = tmp / "data/raw/annual/annual-registry.json"
            reg.write_text(json.dumps({"600233-2024": {"code": "600233", "year": 2024}}),
                           encoding="utf-8")
            db = FakeDb(select_row=("600233", "圆通速递",
                                    "data/raw/annual/manual/600233-2024-manual.pdf"))
            r = delete_report("6002332024", DeleteBody(confirm="圆通速递"), db=db)
            self.assertEqual(r["deleted"], "6002332024")
            sqls = " || ".join(s for s, _ in db.executed)
            self.assertIn("DELETE FROM metrics", sqls)
            self.assertIn("DELETE FROM reports", sqls)
            self.assertFalse(pdf.exists())
            trashed = list((tmp / "data/raw/trash").glob("*.pdf"))
            self.assertEqual(len(trashed), 1)
            self.assertTrue(json.loads(reg.read_text(encoding="utf-8"))
                            ["600233-2024"].get("deleted"))

    def test_parsing_report_cannot_be_deleted(self):
        tmp = Path(__file__).parent / ".tmp-admin-delete2"
        with TempRoot(tmp):
            snap = tmp / "data/raw/annual/ingest-status.json"
            snap.write_text(json.dumps(dict(reports=[dict(rid="6002332024", status="解析中")],
                                            heartbeat=1)), encoding="utf-8")
            db = FakeDb(select_row=("600233", "圆通速递", "data/x.pdf"))
            with self.assertRaises(HTTPException) as ctx:
                delete_report("6002332024", DeleteBody(confirm="圆通速递"), db=db)
            self.assertEqual(ctx.exception.status_code, 409)

    def test_wrong_confirm_rejected(self):
        tmp = Path(__file__).parent / ".tmp-admin-delete3"
        with TempRoot(tmp):
            db = FakeDb(select_row=("600233", "圆通速递", "data/x.pdf"))
            with self.assertRaises(HTTPException) as ctx:
                delete_report("6002332024", DeleteBody(confirm="错误输入"), db=db)
            self.assertEqual(ctx.exception.status_code, 422)


class MetadataEditTests(unittest.TestCase):
    def test_update_name_and_title(self):
        db = FakeDb(select_row=(True, "新公司名", "新标题"))
        r = update("6002332024", Change(enabled=True, name=" 新公司名 ", title="新标题"), db=db)
        self.assertEqual((r["name"], r["title"]), ("新公司名", "新标题"))
        sql, params = db.executed[0]
        self.assertIn("name=%s", sql)
        self.assertIn("title=%s", sql)
        self.assertEqual(params[1], "新公司名")
        self.assertEqual(params[2], "新标题")

    def test_enabled_only_unchanged(self):
        db = FakeDb(select_row=(False, "原公司名", "原标题"))
        update("6002332024", Change(enabled=False), db=db)
        sql, _ = db.executed[0]
        self.assertNotIn("name=%s", sql)


if __name__ == "__main__":
    unittest.main()
