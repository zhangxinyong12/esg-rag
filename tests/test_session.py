"""/session 双凭据登录：ADMIN_PASSWORD 固定密码为主，一次性码为应急通道；任何失败统一 401。"""
import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException, Response

from src.rag.api import Login, login

UNIFORM = "登录凭据有误或已过期，请重试。"


class FakeDb:
    @contextmanager
    def transaction(self):
        yield


@contextmanager
def fake_connect():
    yield FakeDb()


class PasswordLoginTests(unittest.TestCase):
    @patch.dict(os.environ, {"ADMIN_PASSWORD": "pw-secret"})
    @patch("src.rag.api.connect", return_value=fake_connect())
    @patch("src.rag.admin.grant", return_value="session-token")
    def test_password_grants_8h_cookie(self, grant, _):
        response = Response()
        self.assertEqual(login(Login(password="pw-secret"), response), {"ok": True})
        grant.assert_called_once()
        cookie = response.headers["set-cookie"]
        self.assertIn("esg_session=session-token", cookie)
        self.assertIn("Max-Age=28800", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("samesite=strict", cookie.lower())

    @patch.dict(os.environ, {"ADMIN_PASSWORD": "pw-secret"})
    @patch("src.rag.api.connect", return_value=fake_connect())
    @patch("src.rag.admin.grant")
    @patch("src.rag.admin.exchange", return_value=None)
    def test_wrong_password_falls_back_to_code_then_401(self, exchange, grant, _):
        with self.assertRaises(HTTPException) as ctx:
            login(Login(password="wrong"), Response())
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.detail, UNIFORM)
        exchange.assert_called_once()
        grant.assert_not_called()

    @patch.dict(os.environ, {"ADMIN_PASSWORD": "pw-secret"})
    @patch("src.rag.api.connect", return_value=fake_connect())
    @patch("src.rag.admin.exchange", return_value="code-token")
    def test_one_time_code_pasted_into_password_box(self, exchange, _):
        # 应急码可粘贴进同一个密码框：密码路径未命中后转一次性码路径。
        response = Response()
        login(Login(password="one-time-code"), response)
        exchange.assert_called_once_with(unittest.mock.ANY, "one-time-code")
        self.assertIn("esg_session=code-token", response.headers["set-cookie"])

    @patch.dict(os.environ, {"ADMIN_PASSWORD": "pw-secret"})
    @patch("src.rag.api.connect", return_value=fake_connect())
    @patch("src.rag.admin.exchange", return_value="code-token")
    def test_legacy_code_field_still_works(self, exchange, _):
        # 旧字段 code 保持兼容（应急脚本/手工 curl 场景）。
        response = Response()
        login(Login(code="one-time-code"), response)
        self.assertIn("esg_session=code-token", response.headers["set-cookie"])

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.rag.api.connect", return_value=fake_connect())
    @patch("src.rag.admin.exchange", return_value=None)
    @patch("src.rag.admin.grant")
    def test_unset_env_disables_password_path(self, grant, exchange, _):
        # ADMIN_PASSWORD 未设置：密码路径不可用，仍统一 401，且错误文案一致。
        with self.assertRaises(HTTPException) as ctx:
            login(Login(password="anything"), Response())
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.detail, UNIFORM)
        grant.assert_not_called()

    @patch.dict(os.environ, {"ADMIN_PASSWORD": "pw-secret"})
    @patch("src.rag.api.connect", side_effect=AssertionError("空凭据不应触达数据库"))
    def test_empty_credentials_401_without_db(self, _):
        with self.assertRaises(HTTPException) as ctx:
            login(Login(), Response())
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.detail, UNIFORM)


if __name__ == "__main__":
    unittest.main()
