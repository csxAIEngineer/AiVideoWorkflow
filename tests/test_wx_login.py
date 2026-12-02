"""WeChat silent login (auth.wx_login): offline contract for the openid/wxid
resolution gate and the wx_<openid> login-name mapping.

Offline by design (tests/offline_guard.py): no PG, no real WeChat calls; the
code2Session HTTP hop is patched. The PG-backed find-or-create path lives in
tests/test_auth_rpc.py-style integration and is skipped here without PG.
"""

import json
import unittest
from unittest.mock import patch

import end.auth as auth
import end.server as server


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WxUsernameTest(unittest.TestCase):
    def test_real_openid_maps_into_login_space(self):
        openid = "oGZUI0egBJY1zhBYw2KhdUfwVJJE"
        name = auth.wx_username(openid)
        self.assertTrue(name.startswith("wx_"))
        self.assertLessEqual(len(name), 32)
        self.assertRegex(name, auth.USERNAME_RE)

    def test_dev_wxid_maps_deterministically(self):
        wxid = "a1b2c3d4e5f6a1b2c3d4e5f6"
        self.assertEqual(auth.wx_username(wxid), "wx_" + wxid)
        self.assertEqual(auth.wx_username(wxid), auth.wx_username(wxid))

    def test_invalid_openid_rejected(self):
        for bad in ("", "ab", "x" * 65, "bad name!", "o/../../etc"):
            with self.assertRaises(auth.AuthError) as ctx:
                auth.wx_username(bad)
            self.assertEqual(ctx.exception.code, 400)


class DevFallbackGateTest(unittest.TestCase):
    def test_require_mode_closed_without_flag(self):
        with patch.dict("os.environ", {"AIVIDEO_REQUIRE_AUTH": "require", "AIVIDEO_WX_DEV_LOGIN": ""}):
            self.assertFalse(server._wx_dev_login_allowed())

    def test_require_mode_open_with_flag(self):
        with patch.dict("os.environ", {"AIVIDEO_REQUIRE_AUTH": "require", "AIVIDEO_WX_DEV_LOGIN": "1"}):
            self.assertTrue(server._wx_dev_login_allowed())

    def test_non_require_mode_open_by_default(self):
        with patch.dict("os.environ", {"AIVIDEO_REQUIRE_AUTH": "off", "AIVIDEO_WX_DEV_LOGIN": ""}):
            self.assertTrue(server._wx_dev_login_allowed())


class ResolveOpenidTest(unittest.TestCase):
    def _env(self, **over):
        base = {"WX_APPID": "", "WX_SECRET": "", "AIVIDEO_REQUIRE_AUTH": "off", "AIVIDEO_WX_DEV_LOGIN": ""}
        base.update(over)
        return patch.dict("os.environ", base)

    def test_dev_fallback_returns_wxid(self):
        wxid = "a1b2c3d4e5f6a1b2c3d4e5f6"
        with self._env():
            self.assertEqual(server._resolve_wx_openid({"code": "c", "wxid": wxid}), wxid)

    def test_dev_fallback_rejects_bad_wxid(self):
        with self._env():
            with self.assertRaises(server.RpcError) as ctx:
                server._resolve_wx_openid({"code": "c", "wxid": "nope"})
            self.assertEqual(ctx.exception.code, 400)

    def test_require_without_config_is_503(self):
        with self._env(AIVIDEO_REQUIRE_AUTH="require"):
            with self.assertRaises(server.RpcError) as ctx:
                server._resolve_wx_openid({"code": "c", "wxid": "a1b2c3d4e5f6a1b2c3d4e5f6"})
            self.assertEqual(ctx.exception.code, 503)

    def test_code2session_success(self):
        with self._env(WX_APPID="wxappid", WX_SECRET="secret"):
            with patch("urllib.request.urlopen", return_value=_FakeResponse({"openid": "oABC1234567890abcdef12345678"})):
                self.assertEqual(server._resolve_wx_openid({"code": "thecode"}), "oABC1234567890abcdef12345678")

    def test_code2session_errmsg_is_401(self):
        with self._env(WX_APPID="wxappid", WX_SECRET="secret"):
            with patch("urllib.request.urlopen", return_value=_FakeResponse({"errcode": 40029, "errmsg": "invalid code"})):
                with self.assertRaises(server.RpcError) as ctx:
                    server._resolve_wx_openid({"code": "bad"})
                self.assertEqual(ctx.exception.code, 401)

    def test_code2session_network_error_is_502(self):
        with self._env(WX_APPID="wxappid", WX_SECRET="secret"):
            with patch("urllib.request.urlopen", side_effect=OSError("boom")):
                with self.assertRaises(server.RpcError) as ctx:
                    server._resolve_wx_openid({"code": "c"})
                self.assertEqual(ctx.exception.code, 502)

    def test_code2session_requires_code(self):
        with self._env(WX_APPID="wxappid", WX_SECRET="secret"):
            with self.assertRaises(server.RpcError) as ctx:
                server._resolve_wx_openid({"code": ""})
            self.assertEqual(ctx.exception.code, 400)


class ManifestTest(unittest.TestCase):
    def test_wx_login_registered(self):
        entry = server.METHODS.get("auth.wx_login")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["audience"], "user")
        self.assertFalse(entry["admin_only"])


if __name__ == "__main__":
    unittest.main()