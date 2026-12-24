import unittest
import os
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from src.rag import bailian, corpus, evaluate, index, search


class SelectionTests(unittest.TestCase):
    def test_manifest(self):
        rows = corpus.reports()
        self.assertEqual(len(rows), 80)
        self.assertEqual(len({r["code"] for r in rows}), 20)
        for row in rows:
            self.assertEqual(int(row["disclosed"]), int(row["year"])+1)
            self.assertTrue(row["path"].startswith("data/raw/"))
            self.assertNotIn("..", Path(row["path"]).parts)
            self.assertIn(row["announcement_id"], row["url"])
        with self.assertRaises(ValueError):
            corpus.validate(rows[:-1])
        rows[0]["sha256"] = rows[1]["sha256"]
        with self.assertRaises(ValueError):
            corpus.validate(rows)

    def test_titles_and_period(self):
        r = dict(title="2025年度可持续发展报告", is_pdf=True, report_period="2025")
        self.assertTrue(corpus.eligible(r, 2025))
        self.assertFalse(corpus.eligible(r, 2024))
        for suffix in ("（英文版）", "摘要", "专题报告", "（English）", "公告", "简版", "鉴证报告"):
            self.assertFalse(corpus.eligible(dict(r, title=r["title"]+suffix), 2025))
        original = dict(r, disclose_date="2026-05-01", announcement_id="1")
        revised = dict(original, title=r["title"]+"（修订版）")
        self.assertGreater(corpus.priority(revised), corpus.priority(original))

    def test_body_must_be_chinese_matching_full_report(self):
        pages = [("", "中联重科2025年度社会责任报告 2025年1月1日至12月31日 2024年同比")]
        pages += [("", "公司开展员工职业健康培训。" * 50)] * 16
        self.assertTrue(corpus.valid_body(pages, "中联重科", 2025))
        self.assertFalse(corpus.valid_body(pages, "中联重科", 2024))
        self.assertFalse(corpus.valid_body(pages, "其他公司", 2025))
        self.assertFalse(corpus.valid_body(pages[:5], "中联重科", 2025))
        self.assertFalse(corpus.valid_body(pages[:1]+[("", "environment "*100)]*20, "中联重科", 2025))

    def test_questions_cover_comparisons(self):
        items = evaluate.cases()
        self.assertEqual(len({x["question"] for x in items}), 17)
        # 评测集证据键与 annual schema 报告 ID 对应（600233 年报试点）；
        # 末尾 2 题为超范围拒答样本（空 evidence = 无可引用页）。
        content = [x for x in items if x["evidence"]]
        refusals = [x for x in items if not x["evidence"]]
        self.assertEqual(len(content), 15)
        self.assertEqual(len(refusals), 2)
        self.assertTrue(all(x["question"].startswith("圆通速递") for x in content))


class RetrievalTests(unittest.TestCase):
    def test_scope(self):
        codes, years = search.scope("2022年至2025年金风科技和600905如何保护鸟类？")
        self.assertEqual(codes, {"002202", "600905"})
        self.assertEqual(years, set(corpus.YEARS))
        self.assertEqual(search.scope("2030年目标", ["格力电器"], [2024]), ({"000651"}, {2024}))
        for q in ("中联重科2026年", "000001如何治理", "比亚迪2024年", "2021—2023年"):
            with self.assertRaisesRegex(ValueError, "证据不足"):
                search.scope(q)
        with self.assertRaises(ValueError):
            search.scope("测试", ["不存在"])

    def test_scope_annual_index(self):
        # 年报索引：公司词典与年限取自年报登记表（7 家快递，2020-2025，含 HKEX 补零代码）。
        with patch.object(search, "INDEX", "annual"):
            codes, years = search.scope("中通快递2024年的主营业务收入构成是怎样的")
            self.assertEqual(codes, {"205700"})
            self.assertEqual(years, {2024})
            self.assertEqual(search.scope("极兔速递2023年经营亮点"),
                             ({"151900"}, {2023}))
            codes, years = search.scope("圆通速递2020年相比2025年有什么变化")
            self.assertEqual(codes, {"600233"})
            self.assertEqual(years, {2020, 2025})
            for q in ("圆通速递2026年", "中通快递2019年"):
                with self.assertRaisesRegex(ValueError, "证据不足"):
                    search.scope(q)

    def test_tokens_and_header(self):
        self.assertEqual(list(index.tokens("碳排\n放 ESG")), ["碳排", "排放", "esg"])
        self.assertEqual(index.normalize("⻋⽅⾯"), "车方面")
        header = "指标 单位 2024年 2025年"
        lines = [header] + [f"能耗{i} 千瓦时 300 450" for i in range(25)]
        parts = list(index.split(lines, limit=85))
        self.assertTrue(len(parts) > 1)
        self.assertTrue(all(p[0] == header for p in parts))
        self.assertEqual(set(lines), {line for p in parts for line in p})
        self.assertEqual([len(p[0]) for p in index.split(["中"*1701])], [850, 850, 1])

    def test_fusion_and_recall(self):
        self.assertEqual(search.fuse([1, 2], [3, 2])[0], 2)
        self.assertEqual(search.interleave([[1, 2, 3], [4]]), [1, 4, 2, 3])
        ranked = list("abcdefghi")
        self.assertEqual(evaluate.metrics(ranked, {"b", "g"}), (.5, 1, .5))
        self.assertEqual(evaluate.metrics(ranked, {"z"}), (0, 0, 0))

    @patch.object(bailian, "request")
    def test_embedding_order_and_dimension(self, request):
        rows = [{"index": 1, "embedding": [1.0]*1024}, {"index": 0, "embedding": [2.0]+[0.0]*1023}]
        request.return_value = {"output": {"embeddings": rows}}
        vectors = bailian.embed(bailian.MODELS[1], "query", ["问题甲", "问题乙"])
        self.assertEqual(vectors[0, 0], 1)
        np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1)
        rows[0]["embedding"].pop()
        with self.assertRaises(bailian.ServiceError):
            bailian.embed(bailian.MODELS[1], "query", ["问题甲", "问题乙"])

    @patch.object(bailian, "generate")
    def test_unverified_citations_are_dropped(self, generate):
        c = index.Chunk("600519", "贵州茅台", 2025, 41, "案例", "酿酒副产物转化为可降解材料")
        fake = Mock(source_contains=Mock(return_value=True), cite=Mock(return_value="PDF 第 41 页"))
        fact = dict(source=c.key, claim="支持的事实", quote="酿酒副产物转化")
        filters = ({"600519"}, {2024, 2025})
        for bad in [[], [dict(fact, source="假页")], [dict(fact, quote="虚构的不存在引文")]]:
            generate.return_value = {"facts": bad}
            self.assertEqual(search.answer("问题", [c], fake, filters), search.EMPTY)
        generate.return_value = {"facts": [fact]}
        result = search.answer("问题", [c], fake, filters)
        self.assertIn("PDF 第 41 页", result)
        self.assertIn("2024 证据不足", result)
        fake.source_contains.return_value = False
        self.assertEqual(search.answer("问题", [c], fake, filters), search.EMPTY)

    @unittest.skipUnless(os.environ.get("ESG_DB_ROLE"), "需要本地索引")
    def test_real_offline_filters_and_physical_pages(self):
        s = search.Search()
        self.addCleanup(s.db.close)
        self.assertEqual(s.db.execute("SELECT count(DISTINCT report_id) FROM chunks").fetchone()[0], 80)
        q = "贵州茅台2025年怎样利用酿酒副产物开发可降解包装材料？"
        hits = s.rank(q, search.scope(q))
        self.assertEqual(hits[0].key, "600519-2025-41")
        self.assertTrue(all(c.code == "600519" and c.year == 2025 for c in hits))
        self.assertEqual(len(hits), len({c.key for c in hits}))
        self.assertTrue(s.source_contains(hits[0], "可降解PHA材料"))
        for q in ("格力电器2023年和2025年的废旧家电回收", "金风科技和三峡能源2025年如何保护鸟类"):
            codes, years = search.scope(q)
            hits = s.rank(q, (codes, years), k=2)
            self.assertEqual({c.code for c in hits}, codes)
            self.assertEqual({c.year for c in hits}, years)


if __name__ == "__main__":
    unittest.main()
