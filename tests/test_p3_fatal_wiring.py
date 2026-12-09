"""账号级失败不该被写成"这一稿没写好"（实测事故：Arrearage 400）。

旧行为：任何写稿异常都走 `_unfinished_write` → 文案「这一阶段没写完。继续会再写一次。」
+ `retry_write=True`。对欠费/密钥被拒来说，这句话是主动误导：再写一次必然还是同一个 400，
而真正的原因（哪把 key、哪个域名）被埋在第二段。
"""

import io
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from AI.qwen_api.client import QwenError  # noqa: E402
from end import stage_runner  # noqa: E402


class FatalWiringTest(unittest.TestCase):
    def test_a_billing_error_replaces_the_message_and_blocks_retry(self):
        error = QwenError(
            "千问账号欠费（QWEN_API_KEY → maas.qianwenaiapi.com，sha8=d4231e97）。充值后重试。",
            400,
            '{"code":"Arrearage"}',
            category="billing",
        )
        out = stage_runner._unfinished_write("script", {"repairs": 0}, error)
        progress = out.get("progress") or {}
        pipeline = progress.get("pipeline") or {}
        reply = str(progress.get("message") or "")
        self.assertNotIn("继续会再写一次", reply, "账号欠费不该被邀请再试一次：%s" % reply[:120])
        self.assertIn("QWEN_API_KEY", reply, "必须指名是哪把 key：%s" % reply[:120])
        self.assertEqual(False, pipeline.get("retry_write"),
                         "retry_write 必须关掉：%r" % pipeline.get("retry_write"))
        self.assertEqual("", pipeline.get("repair") or "", "非返修，不该填 repair")

    def test_b_ordinary_failure_keeps_the_old_wording_exactly(self):
        """认不出分类的异常一律走老路——这条是防我加分类时把正常返修文案改坏。"""
        error = RuntimeError("机检没过：对白说话人未出现在出场名单里")
        out = stage_runner._unfinished_write("script", {"repairs": 0}, error)
        progress = out.get("progress") or {}
        pipeline = progress.get("pipeline") or {}
        self.assertIn("没写完。继续会再写一次。", str(progress.get("message") or ""))
        self.assertIn("机检没过：对白说话人未出现在出场名单里", repr(out))
        self.assertEqual(True, pipeline.get("retry_write"), "普通失败仍然允许再写一次")
        self.assertEqual("", pipeline.get("fatal"), "非账号错的 fatal 必须是空串（键可以存在）")

    def test_c_real_auth_failure_never_echoes_the_key(self):
        """走**真实**分类路径（HTTPError 403 / AccessDenied），确认只出指纹不出密钥。"""
        import json as _json
        import urllib.error

        secret = "sk-SECRETLINEshouldneverappear0123456789"
        body = _json.dumps({"code": "AccessDenied", "message": "denied"}).encode()

        def denied(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(body))

        from AI.qwen_api.client import QwenClient

        client = QwenClient(api_key=secret, base_url="https://maas.qianwenaiapi.test",
                            opener=denied, env_path=None)
        with self.assertRaises(QwenError) as caught:
            client.request("POST", "/api/v1/x", {"a": 1}, timeout=5)
        error = caught.exception
        message = str(error)
        self.assertEqual("auth", getattr(error, "category", ""), message[:120])
        self.assertIn("sha8=", message, "文案要能对齐是哪把 key：%s" % message[:160])
        self.assertNotIn(secret, message, "密钥原文不许出现在用户可见文案里")
        self.assertFalse(getattr(error, "retryable", True), "密钥被拒不重试")

        out = stage_runner._unfinished_write("asset", {}, error)
        self.assertNotIn(secret, repr(out), "密钥不许经 gate 文案二次泄漏")
        self.assertEqual(False, (out.get("progress") or {}).get("pipeline", {}).get("retry_write"))


if __name__ == "__main__":
    unittest.main()
