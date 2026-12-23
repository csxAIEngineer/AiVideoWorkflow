"""共享账户内省 GET /auth/introspect（docs/pro-shared-auth.md §0/§1）。

路由级测试：回环测试服务器（沿用 test_feed_package 模式）+ mock auth.session_user，
不碰 PG；create_user/login/logout/过期的 PG 级造数留给验证成员（§4 独立测试库）。

    python3 -m pytest tests/test_introspect.py
"""

import http.client
import json
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

SECRET = "test-introspect-secret"
USER = {"id": 7, "username": "alice", "role": "user", "expires_at": "2026-12-15T00:00:00+00:00"}


@pytest.fixture(scope="module", autouse=True)
def _offline():
    from tests.offline_guard import install, uninstall

    install()
    yield
    uninstall()


class IntrospectRouteTest(unittest.TestCase):
    def setUp(self):
        from end.server import Handler

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self._env = patch.dict(os.environ, {"AIVIDEO_INTROSPECT_TOKEN": SECRET})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self.httpd.shutdown()
        self.httpd.server_close()

    def _get(self, token=SECRET, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if token is not None:
            headers["X-Introspect-Token"] = token
        if cookie is not None:
            headers["Cookie"] = cookie
        conn.request("GET", "/auth/introspect", headers=headers)
        response = conn.getresponse()
        status, body = response.status, json.loads(response.read().decode("utf-8"))
        conn.close()
        return status, body

    def test_unset_secret_rejects_everything(self):
        with patch.dict(os.environ):
            os.environ.pop("AIVIDEO_INTROSPECT_TOKEN", None)
            with patch("end.auth.session_user", return_value=dict(USER)) as resolve:
                status, _body = self._get(cookie="aivideo_user=tok")
        self.assertEqual(status, 403)
        resolve.assert_not_called()

    def test_missing_token_is_403(self):
        with patch("end.auth.session_user", return_value=dict(USER)) as resolve:
            status, _body = self._get(token=None, cookie="aivideo_user=tok")
        self.assertEqual(status, 403)
        resolve.assert_not_called()

    def test_wrong_token_is_403(self):
        with patch("end.auth.session_user", return_value=dict(USER)) as resolve:
            status, _body = self._get(token="wrong-secret", cookie="aivideo_user=tok")
        self.assertEqual(status, 403)
        resolve.assert_not_called()

    def test_no_cookie_is_401(self):
        with patch("end.auth.session_user", return_value=dict(USER)) as resolve:
            status, _body = self._get()
        self.assertEqual(status, 401)
        resolve.assert_not_called()

    def test_other_cookie_is_401(self):
        status, _body = self._get(cookie="aivideo_admin=tok")
        self.assertEqual(status, 401)

    def test_valid_session_is_200(self):
        with patch("end.auth.session_user", return_value=dict(USER)) as resolve:
            status, body = self._get(cookie="aivideo_user=tok")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"user_id": 7, "username": "alice", "role": "user", "expires_at": USER["expires_at"]})
        resolve.assert_called_once_with("tok", "user")

    def test_logout_then_401(self):
        # 登出使会话失效：session_user 先返回用户、后返回 None（PG 级造数见 §4）。
        with patch("end.auth.session_user", side_effect=[dict(USER), None]):
            status, _body = self._get(cookie="aivideo_user=tok")
            self.assertEqual(status, 200)
            status, _body = self._get(cookie="aivideo_user=tok")
        self.assertEqual(status, 401)

    def test_expired_session_is_401(self):
        # 过期由 session_user 判定并返回 None；路由级只验证 None → 401。
        with patch("end.auth.session_user", return_value=None):
            status, _body = self._get(cookie="aivideo_user=tok")
        self.assertEqual(status, 401)

    def test_non_loopback_source_is_403(self):
        from end.server import Handler

        handler = Handler.__new__(Handler)
        # 真正的公网地址（203.0.113.0/24 会被 ipaddress 判为私网，不再适用）。
        handler.client_address = ("8.8.8.8", 40000)
        handler.headers = {"X-Introspect-Token": SECRET, "Cookie": "aivideo_user=tok"}
        with patch.object(handler, "_send") as send, patch("end.auth.session_user") as resolve:
            handler._introspect()
        self.assertEqual(send.call_args[0][0], 403)
        resolve.assert_not_called()


class LogoutRouteTest(unittest.TestCase):
    """GET /auth/logout（契约 §3）：清用户会话后回跳 next，仅回环防开放重定向。"""

    def setUp(self):
        from end.server import Handler

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _logout(self, query="", cookie="aivideo_user=tok"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/auth/logout" + query, headers={"Cookie": cookie} if cookie else {})
        response = conn.getresponse()
        status, location = response.status, response.getheader("Location")
        cookies = response.getheader("Set-Cookie") or ""
        response.read()
        conn.close()
        return status, location, cookies

    def test_logout_clears_cookie_and_returns_loopback_next(self):
        with patch("end.auth.logout") as logout:
            status, location, cookies = self._logout("?next=http%3A%2F%2F127.0.0.1%3A3001%2Fcanvas")
        self.assertEqual(status, 302)
        self.assertEqual(location, "http://127.0.0.1:3001/canvas")
        self.assertIn("aivideo_user=", cookies)
        self.assertIn("Max-Age=0", cookies)
        logout.assert_called_once_with("tok", "user")

    def test_non_loopback_next_falls_back_home(self):
        with patch("end.auth.logout"):
            status, location, _cookies = self._logout("?next=https%3A%2F%2Fevil.example%2F")
        self.assertEqual((status, location), (302, "/"))

    def test_missing_next_falls_back_home(self):
        with patch("end.auth.logout"):
            status, location, _cookies = self._logout()
        self.assertEqual((status, location), (302, "/"))

    def test_crlf_next_cannot_inject_headers(self):
        # next 百分位解码后含 CRLF：不得进入 Location（响应头注入），回落首页。
        with patch("end.auth.logout"):
            status, location, _cookies = self._logout(
                "?next=http%3A%2F%2F127.0.0.1%3A3001%2F%0d%0aSet-Cookie:%20aivideo_user=evil")
        self.assertEqual((status, location), (302, "/"))


if __name__ == "__main__":
    unittest.main()
