"""查询分解：拆子问题+同义扩展；成功/失败回退/禁用三态；bailian 超时与单次尝试透传。"""
import os
import unittest
from unittest.mock import patch

from src.rag import bailian, decompose

Q = "圆通速递2024年的员工数量、研发投入、年收入和净收入分别是多少？"
SUBS = ["员工数量", "研发投入", "营业收入（年收入）", "净利润（净收入）"]


def payload(sub_queries):
    return {"choices": [{"message": {"content": '{"sub_queries": %s}' % sub_queries}}]}


class PlanTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DECOMPOSE_ENABLED", None)

    def tearDown(self):
        os.environ.pop("DECOMPOSE_ENABLED", None)

    @patch.object(bailian, "generate",
                  return_value={"sub_queries": ["员工数量", "研发投入", "", "研发投入",
                                               "营业收入（年收入）", "净利润（净收入）"]})
    def test_plan_success_cleans_and_dedupes(self, generate):
        subs, error = decompose.plan(Q)
        self.assertEqual(subs, SUBS)  # 空串剔除、重复去重、保序
        self.assertIsNone(error)
        messages = generate.call_args.args[0]
        self.assertIn("年收入→营业收入", messages[0]["content"])  # 术语映射写进分解提示词
        self.assertIn("净收入→净利润", messages[0]["content"])
        self.assertIn(Q, messages[1]["content"])

    @patch.object(bailian, "generate", return_value={"sub_queries": [Q]})
    def test_plan_single_question_passthrough(self, generate):
        subs, error = decompose.plan(Q)
        self.assertEqual(subs, [Q])
        self.assertIsNone(error)

    @patch.object(bailian, "generate", side_effect=bailian.ServiceError("qwen-flash 连接失败 ReadTimeout"))
    def test_plan_service_error_falls_back(self, generate):
        subs, error = decompose.plan(Q)
        self.assertIsNone(subs)
        self.assertEqual(error, "ServiceError")

    @patch.object(bailian, "generate", return_value={"facts": []})
    def test_plan_bad_format_falls_back(self, generate):
        subs, error = decompose.plan(Q)
        self.assertIsNone(subs)
        self.assertEqual(error, "bad_format")

    @patch.object(bailian, "generate")
    @patch.dict(os.environ, {"DECOMPOSE_ENABLED": "false"})
    def test_disabled_makes_no_call(self, generate):
        self.assertEqual(decompose.plan(Q), (None, None))
        generate.assert_not_called()

    def test_enabled_by_default(self):
        self.assertTrue(decompose.enabled())
        with patch.dict(os.environ, {"DECOMPOSE_ENABLED": "off"}):
            self.assertFalse(decompose.enabled())


class GenerateParamTests(unittest.TestCase):
    @patch.object(bailian, "request",
                  return_value={"choices": [{"message": {"content": '{"sub_queries": ["a"]}'}}]})
    def test_generate_forwards_timeout_and_single_attempt(self, request):
        data = bailian.generate([{"role": "user", "content": "x"}], timeout=(3, 3), attempts=1)
        self.assertEqual(data, {"sub_queries": ["a"]})
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["timeout"], (3, 3))
        self.assertEqual(kwargs["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
