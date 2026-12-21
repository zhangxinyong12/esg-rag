import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from src.rag import artifacts, mineru, structured, ocr


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for module in (artifacts, ocr, mineru):
            patcher = patch.object(module, "OUT", self.base)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.row = dict(announcement_id="101", code="000157", year=2024,
                        name="中联重科", pages=2, sha256="a"*64)

    def make(self, page=1):
        path = self.base / "result.tmp"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("full.md", "示例")
            z.writestr("layout.json", json.dumps({"pdf_info": [
                {"page_idx": i, "preproc_blocks": []} for i in range(2)]}))
            z.writestr("result_content_list.json", json.dumps([
                {"type": "text", "text": "环境管理", "text_level": 1, "page_idx": 0},
                {"type": "text", "text": "绿色生产", "text_level": 2, "page_idx": page},
                {"type": "image", "img_path": "test", "page_idx": page}]))
        return path

    def test_offline_rechunk_and_repair(self):
        path, record = artifacts.publish(self.make(), self.row)
        dest = ocr.output(record)
        dest.parent.mkdir(parents=True)
        sha = "b"*64
        ocr.save(ocr.cache(sha), {"sha256": sha, "params": ocr.PARAMS, "text": "温室气体排放"})
        ocr.save(dest, {"archive": record["sha256"], "params": ocr.PARAMS,
                        "regions": [{"name": "test", "sha256": sha}]})
        path.with_suffix(".json").unlink()
        self.assertIsNone(artifacts.find(self.row))
        self.assertEqual(artifacts.find(self.row, repair=True)[1], record)
        with patch.object(mineru, "api", side_effect=AssertionError):
            pages, parts, _ = structured.parse(self.row)
            self.assertEqual(len(pages), 2)
            self.assertEqual(parts[-1].page, 2)
            self.assertEqual(parts[-1].section, "环境管理 / 绿色生产 / 图片文字 OCR")
            self.assertIn("温室气体排放", pages[-1][1])
            self.assertEqual(structured.parse(self.row)[1], parts)
        with patch.dict(artifacts.CONFIG, language="changed"):
            self.assertIsNone(artifacts.find(self.row))
        self.assertIsNone(artifacts.find(dict(self.row, sha256="b"*64)))
        path.write_bytes(b"corrupt")
        self.assertIsNone(artifacts.find(self.row, repair=True))

    def test_merged_paragraph_returns_to_its_physical_page(self):
        pages = [{"para_blocks": [{"lines": [{"spans": [
            {"content": "跨 页段尾", "cross_page": True}]}]}]}, {}]
        entries = {0: [{"type": "text", "text": "前页正文跨页 段尾"}], 1: []}
        structured.physical_pages(pages, entries)
        self.assertEqual(entries[0][0]["text"], "前页正文")
        self.assertEqual(entries[1][0]["text"], "跨页 段尾")

    def test_page_boundary(self):
        with self.assertRaises(ValueError):
            artifacts.publish(self.make(2), self.row)
        self.assertIsNone(artifacts.find(self.row))

    def test_repeated_table_units_spans(self):
        markup = ('<table><tr><td rowspan="2">指标</td><td rowspan="2">单位</td>'
                  '<td colspan="2">报告年度</td></tr><tr><td>2024</td><td>2025</td></tr>'
                  + '<tr><td>回收量</td><td>吨</td><td>5</td><td>8</td></tr>'*10+'</table>')
        parts = list(structured.table_parts(markup, ["资源利用"], limit=93))
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertIn("指标 | 单位 | 报告年度 | 报告年度", part)
            self.assertIn("指标 | 单位 | 2024 | 2025", part)
        self.assertEqual(sum(p.count("回收量 | 吨 | 5 | 8") for p in parts), 10)

    @patch.dict(os.environ, MINERU_API_TOKEN="unit-test")
    @patch("requests.Session.request")
    def test_only_official_api_and_no_redirects(self, request):
        with self.assertRaises(mineru.Stop):
            mineru.api("https://invalid.example")
        request.assert_not_called()
        request.return_value.status_code = 302
        request.return_value.__enter__.return_value = request.return_value
        with self.assertRaises(mineru.Stop):
            mineru.api("extract-results/batch/test")
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        with self.assertRaises(mineru.Stop):
            mineru.transfer("https://example.invalid/result", self.base/"result.zip", False)
        self.assertNotIn("headers", request.call_args.kwargs)
