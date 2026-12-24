"""结构化指标直答路径测试：别名解析、纯查表返回、命中分级。"""
import unittest
from unittest.mock import Mock

from src.rag import metrics_query


class Rows(list):
    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


def fake_db(metrics_rows=(), chunk_bodies=(), report_rows=()):
    """按 SQL 特征路由的 metrics_query 替身 db。"""

    class FakeDb(Mock):
        pass

    db = FakeDb()
    reports_seen = []

    def execute(sql, params=None):
        if "FROM metrics" in sql:
            return Rows(metrics_rows)
        if "FROM chunks" in sql:
            return Rows(chunk_bodies)
        if "FROM reports" in sql:
            reports_seen.append(params)
            return Rows(report_rows)
        raise AssertionError(sql)

    db.execute.side_effect = execute
    db.reports_seen = reports_seen
    return db


METRIC_ROW = ("600233", "归属于上市公司股东的净利润", 2024, "401,233.39", "万元", 8,
              "七、近三年主要会计数据和财务指标 / (一 )主要会计数据", "1223374217")
CHUNK_ROW = ("主要会计数据 | 2024 年 | 2023 年\n归属于上市公司股东的净利润 | 401,233.39 | 372,254.23 | 7.78")
# 报告行按 source_report_id 集合查询：(id, code, name, title, pages)
REPORT_ROW_2023 = ("1219832303", "600233", "圆通速递", "圆通速递股份有限公司2023年年度报告", 310)
REPORT_ROW_2024 = ("1223374217", "600233", "圆通速递", "圆通速递股份有限公司2024年年度报告", 301)
REPORT_ROW = REPORT_ROW_2024


class ExtractTests(unittest.TestCase):
    def test_long_alias_wins_over_substring(self):
        # 「归属于上市公司股东的净利润」长键优先，不被「净利润」抢先映射。
        self.assertEqual(metrics_query.extract_metrics("归属于上市公司股东的净利润是多少"),
                         ["归属于上市公司股东的净利润"])

    def test_multiple_metrics_in_order(self):
        q = "2024和2025年年度，员工数量、研发支出、年收入、净收入、营收等方面分别是多少"
        self.assertEqual(metrics_query.extract_metrics(q),
                         ["员工总数", "研发费用", "营业收入", "归属于上市公司股东的净利润"])

    def test_no_metric_no_match(self):
        self.assertEqual(metrics_query.extract_metrics("你是谁"), [])

    def test_years_extracted(self):
        self.assertEqual(metrics_query.extract_years("2024和2025年年度"), [2024, 2025])
        self.assertEqual(metrics_query.extract_years("没有年份"), [])


class QueryMetricsTests(unittest.TestCase):
    def test_all_matched_returns_facts(self):
        db = fake_db(metrics_rows=[METRIC_ROW],
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW])
        r = metrics_query.query_metrics(
            "圆通速递2024年净收入是多少？", ["600233"], [2024], db)
        self.assertEqual(r["status"], "all")
        self.assertEqual(r["matched"], ["归属于上市公司股东的净利润"])
        self.assertEqual(len(r["facts"]), 1)
        f = r["facts"][0]
        self.assertEqual(f["code"], "600233")
        self.assertEqual(f["year"], 2024)
        self.assertEqual(f["page"], 8)
        self.assertIn("401,233.39", f["claim"])
        self.assertIn("归属于上市公司股东的净利润", f["quote"])

    def test_partial_matched_splits(self):
        db = fake_db(metrics_rows=[METRIC_ROW],
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW])
        r = metrics_query.query_metrics(
            "圆通速递2024年净利润和员工数量分别是多少？", ["600233"], [2024], db)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["matched"], ["归属于上市公司股东的净利润"])
        self.assertEqual(r["missing"], ["2024年员工总数"])

    def test_missing_year_not_filled_by_other_year(self):
        # 复现：问 2023 销售费用（表缺该年），不得静默当作全命中；
        # 2023 年该指标必须进 missing 供混合路径定向补齐。
        rows = [("600233", "营业收入", 2023, "57,684,349,587.96", "元", 6, "主要财务指标"),
                ("600233", "营业收入", 2024, "69,032,666,856.95", "元", 116, "合并利润表"),
                ("600233", "销售费用", 2024, "219,810,608.80", "元", 116, "合并利润表")]
        db = fake_db(metrics_rows=rows,
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW_2023, REPORT_ROW_2024])
        r = metrics_query.query_metrics(
            "圆通速递2024年营业收入和2023年销售费用分别是多少？", ["600233"], [2023, 2024], db)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["missing"], ["2023年销售费用"])
        self.assertFalse(any(f["year"] == 2023 and "销售费用" in f["claim"] for f in r["facts"]))

    def test_none_matched_falls_back(self):
        db = fake_db()
        r = metrics_query.query_metrics(
            "圆通速递2024年营业利润是多少？", ["600233"], [2024], db)
        self.assertEqual(r["status"], "none")
        self.assertEqual(r["facts"], [])

    def test_no_companies_never_direct(self):
        db = fake_db(metrics_rows=[METRIC_ROW])
        r = metrics_query.query_metrics("2024年净利润是多少？", [], [2024], db)
        self.assertEqual(r["status"], "none")

    def test_multi_year_rows_all_matched(self):
        rows = [METRIC_ROW,
                ("600233", "归属于上市公司股东的净利润", 2025, "432,235.06", "万元", 8,
                 "七、近三年主要会计数据和财务指标 / (一 )主要会计数据", "1225153858")]
        report_2025 = ("1225153858", "600233", "圆通速递",
                       "圆通速递股份有限公司2025年年度报告", 305)
        db = fake_db(metrics_rows=rows,
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW_2024, report_2025])
        r = metrics_query.query_metrics(
            "圆通速递2024和2025年净利润分别是多少？", ["600233"], [2024, 2025], db)
        self.assertEqual(r["status"], "all")
        self.assertEqual({f["year"] for f in r["facts"]}, {2024, 2025})
        self.assertEqual({f["id"] for f in r["facts"]}, {"1223374217", "1225153858"})

    def test_quote_fallback_strips_page_link(self):
        # 双落空（页内无表行、全文搜索无指标行）→ quote 占位 + 页码链接去除（page=None）。
        db = fake_db(metrics_rows=[METRIC_ROW],
                     chunk_bodies=[("经营讨论与分析摘要，无表格行",)],
                     report_rows=[REPORT_ROW_2024])
        r = metrics_query.query_metrics(
            "圆通速递2024年净利润是多少？", ["600233"], [2024], db)
        self.assertIsNone(r["facts"][0]["page"])
        self.assertEqual(r["facts"][0]["quote"], "归属于上市公司股东的净利润")

    def test_legacy_rows_fall_back_to_code_year(self):
        # 复现：未回填 source_report_id 的旧行走 (code, year) 回退，
        # fact 仍须拿到真实公司名与年报，而非空值/代码。
        legacy = ("600233", "归属于上市公司股东的净利润", 2024, "401,233.39", "万元", 8,
                  "七、近三年主要会计数据和财务指标 / (一 )主要会计数据", None)
        by_code = ("600233", 2024, "1223374217", "圆通速递",
                   "圆通速递股份有限公司2024年年度报告", 301)
        db = fake_db(metrics_rows=[legacy],
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[by_code])
        r = metrics_query.query_metrics(
            "圆通速递2024年净利润是多少？", ["600233"], [2024], db)
        f = r["facts"][0]
        self.assertEqual(f["id"], "1223374217")
        self.assertEqual(f["name"], "圆通速递")
        self.assertIn("圆通速递2024年", f["claim"])
        self.assertEqual(f["page"], 8)

    def test_missing_year_not_filled_by_other_year(self):
        # 复现：问 2023 销售费用（表缺该年），不得静默当作全命中；
        # 2023 年该指标必须进 missing 供混合路径定向补齐。
        rows = [("600233", "营业收入", 2023, "57,684,349,587.96", "元", 6, "主要财务指标", "1223374217"),
                ("600233", "营业收入", 2024, "69,032,666,856.95", "元", 116, "合并利润表", "1223374217"),
                ("600233", "销售费用", 2024, "219,810,608.80", "元", 116, "合并利润表", "1223374217")]
        db = fake_db(metrics_rows=rows,
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW_2024])
        r = metrics_query.query_metrics(
            "圆通速递2024年营业收入和2023年销售费用分别是多少？", ["600233"], [2023, 2024], db)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["missing"], ["2023年销售费用"])
        self.assertFalse(any(f["year"] == 2023 and "销售费用" in f["claim"] for f in r["facts"]))

    def test_fact_report_matches_metric_year(self):
        # 复现：fact 绑定 source_report_id 指向的年报，而非任意年份的报告行。
        db = fake_db(metrics_rows=[METRIC_ROW],
                     chunk_bodies=[(CHUNK_ROW,)],
                     report_rows=[REPORT_ROW_2024])
        r = metrics_query.query_metrics(
            "圆通速递2024年净利润是多少？", ["600233"], [2024], db)
        f = r["facts"][0]
        self.assertEqual(f["id"], "1223374217")
        self.assertEqual(f["title"], "圆通速递股份有限公司2024年年度报告")
        self.assertEqual(f["pages"], 301)
        self.assertEqual(f["page"], 8)


if __name__ == "__main__":
    unittest.main()
