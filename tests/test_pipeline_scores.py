"""检索分数透传：rank 命中携带 bm25/dense/rrf 三种分数，融合顺序语义不变。"""
import unittest
from unittest.mock import Mock

from src.rag.search import Search, fuse, rrf


def fake_search(bm25_rows, dense_rows, chunk_rows):
    """不连库的 Search 替身：按 SQL 特征返回合成行，覆盖 rank() 的全部取数路径。"""
    s = Search.__new__(Search)
    s.index = "baseline"
    s.model = "test-model"
    s.reports = {("600519", 2025): {"name": "贵州茅台"}}

    def execute(sql, params=None):
        if "sum(q.idf" in sql:
            return list(bm25_rows)
        if "<=>" in sql:
            return list(dense_rows)
        if "c.id=ANY" in sql:
            return list(chunk_rows)
        raise AssertionError(sql)

    s.db = Mock(execute=execute)
    return s


class FuseTests(unittest.TestCase):
    def test_fuse_order_semantics_unchanged(self):
        # 既有语义：两路融合按 RRF 降序，单路原样返回。
        self.assertEqual(fuse([1, 2], [3, 2])[0], 2)
        self.assertEqual(fuse([5, 6]), [5, 6])

    def test_fuse_keeps_rrf_values(self):
        # fuse 保持只返回融合序；融合值由 rrf 一并给出，两函数同式同序。
        order, rrf_values = rrf([1, 2], [3, 2])
        self.assertEqual(order, fuse([1, 2], [3, 2]))
        self.assertEqual(set(rrf_values), {1, 2, 3})
        # 2 在两路均为第 2 位：1/62 + 1/62。
        self.assertEqual(rrf_values[2], round(2 / 62, 4))
        self.assertTrue(all(v > 0 for v in rrf_values.values()))


class RankScoreTests(unittest.TestCase):
    def test_rank_hits_carry_three_scores(self):
        s = fake_search(
            bm25_rows=[(11, "600519", 2025, 41, 3.14159265), (12, "600519", 2025, 42, 2.5)],
            dense_rows=[(12, "600519", 2025, 42, 0.05555554), (13, "600519", 2025, 41, 0.12)],
            chunk_rows=[
                (11, "600519", "贵州茅台", 2025, 41, "环境", "正文甲", None),
                (12, "600519", "贵州茅台", 2025, 42, "治理", "正文乙", None),
                (13, "600519", "贵州茅台", 2025, 41, "环境", "正文丙", None),
            ])
        hits = s.rank("贵州茅台2025年的环境措施", ({"600519"}, {2025}), vector="[0.1]")
        # 融合序 12 > 11 > 13；同页 13 被 11 挤掉，去重保序。
        self.assertEqual([h.key for h in hits], ["600519-2025-42", "600519-2025-41"])
        self.assertTrue(all({"bm25", "dense", "rrf"} <= set(h.scores) for h in hits))
        # 12 在 BM25 第 2 位、稠密第 1 位。
        self.assertEqual(hits[0].scores, {"bm25": 2.5, "dense": 0.0556, "rrf": round(1 / 62 + 1 / 61, 4)})
        # 11 未进稠密路，该分量如实为 None。
        self.assertEqual(hits[1].scores, {"bm25": 3.1416, "dense": None, "rrf": round(1 / 61, 4)})

    def test_rank_dense_only_marks_bm25_none(self):
        s = fake_search(
            bm25_rows=[],
            dense_rows=[(13, "600519", 2025, 41, 0.12)],
            chunk_rows=[(13, "600519", "贵州茅台", 2025, 41, "环境", "正文丙", None)])
        hits = s.rank("问题", (set(), set()), vector="[0.2]", dense_only=True)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].scores, {"bm25": None, "dense": 0.12, "rrf": round(1 / 61, 4)})


if __name__ == "__main__":
    unittest.main()
