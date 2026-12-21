import unittest
from unittest.mock import Mock

from src.rag.experiment import score
from src.rag.family import children, parents
from src.rag.index import Chunk
from src.rag.langfuse_sync import payloads
from src.rag.search import context


class FamilyTests(unittest.TestCase):
    def test_overlap_table_header_and_units(self):
        long = "中文报告段落。" * 160
        blocks = list(children(long))
        self.assertLessEqual(max(map(len, blocks)), 420)
        self.assertEqual(blocks[0][-60:], blocks[1][:60])
        header = "温室气体数据\n指标 | 单位 | 2024 | 2025"
        table = header + "\n" + "\n".join(["排放量 | 吨 | 32 | 29"] * 83)
        self.assertTrue(all(t.startswith(header) and len(t) <= 420 for t in children(table)))

    def test_no_cross_section_and_keep_pages(self):
        groups = list(parents([(1, "环境", "甲"*800), (2, "环境", "乙"*750),
                               (2, "环境", "丙"*800), (2, "社会", "防灾减灾")]))
        self.assertEqual(len(groups), 3)
        self.assertEqual([p for p, _ in groups[0][1]], [1, 2])
        self.assertEqual(groups[-1][0], "社会")

    def test_parent_dedup_and_page_specific_context_score(self):
        s = Mock()
        s.db.execute.return_value = [(1, [[4, "中文环境证据"], [5, "其他原文"]])]
        hits = [Chunk("600519", "贵州茅台", 2025, 5, "环境", "其他", 1),
                Chunk("600519", "贵州茅台", 2025, 4, "环境", "中文", 1)]
        evidence, src, tokens = context(s, hits)
        self.assertLessEqual(tokens, 6144)
        self.assertEqual(len(evidence), 2)
        self.assertEqual([p.page for p in src.values()], [5, 4])
        scores = score(hits, src.values(), [[("600519-2025-4", "环境证据")]])
        self.assertEqual(scores["recall@5"], 0)
        self.assertEqual(scores["page_recall@5"], 1)
        self.assertEqual(scores["context_recall"], 1)
        self.assertEqual(score(hits, src.values(), [[("600519-2025-5", "环境证据")]])["context_recall"], 0)

    def test_telemetry_does_not_include_report_text(self):
        run = dict(name="dev-aabbccddee-1122334455-8f2c91aa", blind=False, reports=75,
                   dataset_sha256="d"*64, corpus_sha256="c"*64)
        row = dict(arm="A", question_sha256="e"*64, units=1, tokens=30, retrieval_ms=3,
                   expand_ms=2, scores={"recall@5": 1.0}, answer="保密原文", question="隐私问题")
        first = payloads(run, row)
        self.assertNotIn("保密原文", repr(first))
        self.assertNotIn("隐私问题", repr(first))
        second = payloads(run, dict(row, arm="B"))
        self.assertEqual(first[0]["id"], second[0]["id"])
        self.assertNotEqual(first[2], second[2])

    def test_group_scoring_and_blind_units(self):
        from src.rag.experiment import group, units
        blind_case = dict(answerable=True, evidence_groups=[
            dict(fact="事实甲", alternatives=[
                dict(code="000157", year=2022, page=15, anchors=["危废库", "废气"]),
                dict(code="000157", year=2022, page=16, anchors=[], visual_anchors=["图3"])])])
        gold = units(blind_case)
        self.assertEqual(len(gold), 1)
        # 单组等效页仍是单页题：任一备选页满足即算该组命中。
        self.assertEqual(group(gold), "单页")
        # 两处必答事实（不同报告年）才是真正的跨页题。
        cross = gold + [[("000157-2024-41", "试点项目")]]
        self.assertEqual(group(cross), "跨年度")
        same_year_cross = [[("000157-2022-15", "甲")], [("000157-2022-40", "乙")]]
        self.assertEqual(group(same_year_cross), "跨页")
        # 组内任一备选页命中即算该组满足；锚点含图片文字。
        hits = [Chunk("000157", "中联重科", 2022, 16, "环境", "其他图片内容")]
        scores = score(hits, [], gold)
        self.assertEqual(scores["mrr"], 0)  # 首选块不含锚点，仅页级命中
        self.assertEqual(scores["page_recall@5"], 1)
        self.assertEqual(scores["recall@5"], 0)
        hits = [Chunk("000157", "中联重科", 2022, 15, "环境", "危废库废气在线监测")]
        scores = score(hits, hits, gold)
        self.assertEqual(scores["mrr"], 1)
        self.assertEqual(scores["recall@5"], 1)
        self.assertEqual(scores["context_recall"], 1)
        # 多组需全部满足，缺一组即不完整。
        two = gold + [[("600519-2025-41", "可降解PHA材料")]]
        self.assertEqual(score(hits, hits, two)["context_complete"], 0)
        self.assertEqual(score(hits, hits, two)["recall@10"], 0.5)
        # 拒答题不计入召回分母，只保留拒答评分。
        self.assertEqual(units(dict(answerable=False, evidence_groups=blind_case["evidence_groups"])), [])
        self.assertEqual(group([]), "拒答")
        # 旧开发集证据字典按组兼容。
        old = units(dict(evidence={"600519-2025-41": "可降解PHA材料"}))
        self.assertEqual(old, [[("600519-2025-41", "可降解PHA材料")]])

    def test_budget_caps_full_passages(self):
        hits = [Chunk("600519", "贵州茅台", 2025, n, "环境", "节能减排"*300) for n in range(1, 11)]
        packed, _, tokens = context(Mock(), hits)
        self.assertGreater(len(packed), 0)
        self.assertLess(len(packed), len(hits))
        self.assertLessEqual(tokens, 6144)
