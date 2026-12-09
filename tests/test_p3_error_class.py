"""P3 账号级错误分类（欠费 / 鉴权 / 限流 / 模型参数）。

起因是 happywan 项目那次实测：网关返回 400 `{"code":"Arrearage", ...}`，
`AI/qwen_api/client.py:_open` 把它和 429、超时包成同一句「千问返回 400：…」，
于是重试 100% 无用的欠费一路烧进返修循环，而且文案不说是哪把 key（logs/ai.log:53372）。

这里全部离网：opener 只负责抛一个 HTTPError。覆盖六件事——
1. `Arrearage` → fatal、不可重试，文案指名 `QWEN_API_KEY → maas.qianwenaiapi.com`，
   只有 sha8= 指纹，绝不出现密钥明文；
2. 429 / `Throttling.*` → 仍然可重试、不是 fatal，文案保持改动前那句（不误杀）；
3. `ModelNotFound` / `InvalidParameter` → 不可重试，但不是账号问题，文案不提充值；
4. 认不出的 400 → 消息与分类上线前逐字相同，category 空串，行为不变；
5. detail 超长时照旧截到 800 字（老路径与新路径同一个预算）；
6. `AI/agent/model.py` 不再把 QwenError 折成 `RuntimeError(str(error))`：
   类型与 status / category / fatal 都留给上层去填 report["fatal"]。
"""

import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from AI.agent.model import LLMModel
from AI.qwen_api.client import (
    CATEGORY_AUTH,
    CATEGORY_BILLING,
    CATEGORY_MODEL_PARAM,
    CATEGORY_THROTTLE,
    FATAL_CATEGORIES,
    QwenClient,
    QwenError,
    account_fatal_reason,
    classify_qwen_error,
    key_fingerprint,
)

QWEN_HOST = "https://maas.qianwenaiapi.com"
BAILIAN_HOST = "https://ws-8evxvt491lthrh43.cn-beijing.maas.aliyuncs.com"
# 只在断言「文案里没有密钥明文」时用；任何时候都不该出现在报错里。
SECRET = "sk-live-0UT4nf3ld-donotprint"
ENV_PATH = "/tmp/aivideo-no-env"

# 实测那条（logs/ai.log:53372），只换了 request_id。
ARREARAGE_BODY = json.dumps(
    {
        "request_id": "7193de98-6737-9547-840c-b4e7f70067e4",
        "code": "Arrearage",
        "message": "Access denied, please make sure your account is in good standing. "
        "For details, see: https://help.aliyun.com/zh/model-studio/error-code#overdue-payment",
    },
    ensure_ascii=False,
)
THROTTLE_BODY = json.dumps(
    {"request_id": "req-429", "code": "Throttling.RateQuota", "message": "Requests throttling triggered."},
    ensure_ascii=False,
)
MODEL_BODY = json.dumps(
    {"request_id": "req-404", "code": "ModelNotFound", "message": "Model not exist."},
    ensure_ascii=False,
)


class _Body(object):
    def __init__(self, payload):
        self.payload = payload if isinstance(payload, bytes) else payload.encode("utf-8")

    def read(self):
        return self.payload

    def close(self):
        return None


def _http_error(status, body):
    return urllib.error.HTTPError(QWEN_HOST, status, "Error", {}, _Body(body))


def _client(body, status, base_url=QWEN_HOST, api_key=SECRET):
    def opener(request, timeout=None):
        raise _http_error(status, body)

    return QwenClient(api_key=api_key, base_url=base_url, opener=opener, env_path=ENV_PATH)


def _raise_from(client):
    try:
        client.request("POST", "/api/v1/services/aigc/video-generation/video-synthesis", {"model": "happywan-prime"})
    except QwenError as error:
        return error
    raise AssertionError("opener 应该抛 HTTPError")


class ClassificationTest(unittest.TestCase):
    def test_code_families(self):
        cases = (
            (400, {"code": "Arrearage"}, CATEGORY_BILLING),
            (403, {"code": "AccessDenied"}, CATEGORY_AUTH),
            (401, {"code": "invalid_api_key"}, CATEGORY_AUTH),
            (429, {"code": "Throttling.AllocationQuota"}, CATEGORY_THROTTLE),
            (429, {"error": {"code": "insufficient_quota"}}, CATEGORY_THROTTLE),
            (404, {"code": "model_not_found"}, CATEGORY_MODEL_PARAM),
            (400, {"code": "InvalidParameter"}, CATEGORY_MODEL_PARAM),
            (400, {"code": "SomethingElse"}, ""),
            (500, {"code": "InternalError"}, ""),
        )
        for status, payload, expected in cases:
            with self.subTest(status=status, code=payload.get("code")):
                self.assertEqual(classify_qwen_error(status, json.dumps(payload)), expected)

    def test_billing_family_siblings(self):
        # 文档里的同族写法（含上游点名的 PostpaidAccountOverdue）都落 billing。
        for code in ("AccountOverdue", "PostpaidBillOverdue", "PrepaidBillOverdue", "isv.OUT_OF_SERVICE", "PostpaidAccountOverdue"):
            with self.subTest(code=code):
                self.assertEqual(classify_qwen_error(400, json.dumps({"code": code})), CATEGORY_BILLING)

    def test_unknown_returns_empty_without_guessing(self):
        self.assertEqual(classify_qwen_error(None, ""), "")
        self.assertEqual(classify_qwen_error(0, "not json"), "")
        self.assertEqual(classify_qwen_error("499", ""), "")
        self.assertEqual(FATAL_CATEGORIES, (CATEGORY_BILLING, CATEGORY_AUTH))


class ArrearageTest(unittest.TestCase):
    def setUp(self):
        self.error = _raise_from(_client(ARREARAGE_BODY, 400))
        self.text = str(self.error)

    def test_marked_fatal_and_not_retryable(self):
        self.assertEqual(self.error.category, CATEGORY_BILLING)
        self.assertTrue(self.error.fatal)
        self.assertFalse(self.error.retryable)
        self.assertEqual(self.error.status, 400)

    def test_copy_names_the_key_variable_and_host(self):
        self.assertIn("欠费", self.text)
        self.assertIn("QWEN_API_KEY", self.text)
        self.assertIn("maas.qianwenaiapi.com", self.text)
        self.assertIn("sha8=", self.text)
        self.assertIn("充值", self.text)

    def test_copy_never_prints_the_secret(self):
        self.assertNotIn(SECRET, self.text)
        self.assertNotIn(SECRET[3:], self.text)
        fingerprint = key_fingerprint(SECRET)
        self.assertEqual(len(fingerprint), 8)
        self.assertIn("sha8=%s" % fingerprint, self.text)
        self.assertEqual(key_fingerprint(""), "")

    def test_vendor_detail_and_request_id_survive(self):
        self.assertIn("Arrearage", self.text)
        self.assertIn("7193de98-6737-9547-840c-b4e7f70067e4", self.text)
        self.assertEqual(self.error.body, ARREARAGE_BODY)

    def test_fatal_reason_is_the_field_value(self):
        # 上层填 report["fatal"] 用的就是这个串（Agents/worker.py:decide 读 report["fatal"]）。
        self.assertEqual(account_fatal_reason(self.error), self.text)
        self.assertEqual(account_fatal_reason(QwenError("千问没有返回 JSON")), "")


class ThrottleTest(unittest.TestCase):
    def test_429_stays_retryable(self):
        error = _raise_from(_client(THROTTLE_BODY, 429))
        self.assertEqual(error.category, CATEGORY_THROTTLE)
        self.assertTrue(error.retryable)
        self.assertFalse(error.fatal)
        self.assertEqual(account_fatal_reason(error), "")

    def test_429_copy_is_the_old_string(self):
        # 分类不许把可重试的限流改出新文案：end/render_loop.is_transient 读的就是这句。
        error = _raise_from(_client(THROTTLE_BODY, 429))
        self.assertEqual(str(error), "千问返回 429：%s" % THROTTLE_BODY)

    def test_bare_429_without_code(self):
        error = _raise_from(_client("<html>Too Many Requests</html>", 429))
        self.assertEqual(error.category, CATEGORY_THROTTLE)
        self.assertTrue(error.retryable)
        self.assertEqual(str(error), "千问返回 429：<html>Too Many Requests</html>")


class AuthTest(unittest.TestCase):
    def test_401_names_the_variable(self):
        body = json.dumps({"request_id": "r1", "code": "InvalidApiKey", "message": "Invalid API-key provided."})
        error = _raise_from(_client(body, 401))
        self.assertEqual(error.category, CATEGORY_AUTH)
        self.assertTrue(error.fatal)
        self.assertFalse(error.retryable)
        self.assertIn("QWEN_API_KEY", str(error))
        self.assertNotIn(SECRET, str(error))

    def test_bailian_host_names_dashscope(self):
        # 百炼那条通道复用同一个客户端：报错要指 DASHSCOPE_API_KEY，不能赖给 QWEN_API_KEY。
        body = json.dumps({"code": "AccessDenied", "message": "Access denied."})
        error = _raise_from(_client(body, 403, base_url=BAILIAN_HOST, api_key="dash-" + SECRET))
        text = str(error)
        self.assertEqual(error.category, CATEGORY_AUTH)
        self.assertIn("DASHSCOPE_API_KEY", text)
        self.assertIn("ws-8evxvt491lthrh43.cn-beijing.maas.aliyuncs.com", text)
        self.assertNotIn("QWEN_API_KEY", text)
        self.assertNotIn(SECRET, text)

    def test_status_only(self):
        self.assertEqual(classify_qwen_error(403, "gateway said no"), CATEGORY_AUTH)


class ModelParameterTest(unittest.TestCase):
    def test_model_not_found_is_not_an_account_problem(self):
        error = _raise_from(_client(MODEL_BODY, 404))
        self.assertEqual(error.category, CATEGORY_MODEL_PARAM)
        self.assertFalse(error.retryable)
        self.assertFalse(error.fatal)
        self.assertEqual(account_fatal_reason(error), "")
        text = str(error)
        self.assertIn("千问没有这个模型", text)
        self.assertNotIn("充值", text)
        self.assertNotIn("欠费", text)
        self.assertNotIn(SECRET, text)

    def test_invalid_parameter_copy_is_separate(self):
        body = json.dumps({"code": "InvalidParameter", "message": "url invalid"})
        error = _raise_from(_client(body, 400))
        self.assertEqual(error.category, CATEGORY_MODEL_PARAM)
        self.assertFalse(error.retryable)
        text = str(error)
        self.assertIn("参数", text)
        self.assertNotIn("充值", text)
        self.assertNotIn("余额不足", text)

    def test_400_model_not_found_still_reads_as_model(self):
        error = _raise_from(_client(MODEL_BODY, 400))
        self.assertIn("千问没有这个模型", str(error))


class LegacyPathTest(unittest.TestCase):
    """认不出的一律逐字保持分类上线前的行为。"""

    def test_unrecognized_400_message_is_untouched(self):
        body = '{"request_id":"r9","code":"InternalErrorForTest","message":"nope"}'
        error = _raise_from(_client(body, 400))
        self.assertEqual(str(error), "千问返回 400：%s" % body)
        self.assertEqual(error.category, "")
        self.assertEqual(error.status, 400)
        self.assertEqual(error.body, body)
        self.assertFalse(error.fatal)
        self.assertTrue(error.retryable)
        self.assertEqual(account_fatal_reason(error), "")

    def test_500_is_not_classified(self):
        body = json.dumps({"code": "InternalError", "message": "boom"})
        error = _raise_from(_client(body, 500))
        # InternalError 不在四族里：500 该由上层的老重试逻辑判，这里不抢。
        self.assertEqual(error.category, "")
        self.assertEqual(str(error), "千问返回 500：%s" % body)
        self.assertTrue(error.retryable)

    def test_long_detail_truncation_unchanged(self):
        long_body = json.dumps({"code": "WeirdThing", "message": "x" * 3000}, ensure_ascii=False)
        error = _raise_from(_client(long_body, 400))
        self.assertEqual(str(error), "千问返回 400：%s" % long_body[:800])
        self.assertNotIn("x" * 801, str(error))
        # body 留全量，与改动前一致：截断只发生在文案上。
        self.assertEqual(error.body, long_body)

    def test_fatal_copy_uses_the_same_budget(self):
        padded = json.dumps(
            {"code": "Arrearage", "message": "Access denied, please make sure your account is in good standing. " + "y" * 3000},
            ensure_ascii=False,
        )
        error = _raise_from(_client(padded, 400))
        self.assertIn("y" * 700, str(error))
        self.assertNotIn("y" * 801, str(error))
        self.assertEqual(error.body, padded)

    def test_plain_qwen_error_keeps_defaults(self):
        # 别的 raise 点（未配置 KEY、缺 task_id…）没传 category：一律未分类、可重试、非 fatal。
        error = QwenError("未配置 QWEN_API_KEY")
        self.assertEqual(error.category, "")
        self.assertFalse(error.fatal)
        self.assertTrue(error.retryable)
        self.assertIs(error.status, None)
        self.assertEqual(error.body, "")
        self.assertTrue(isinstance(error, RuntimeError))

    def test_constructor_classifies_from_status_only(self):
        # 只带 body/status 的老 raise 也自动拿到分类，但文案不动。
        error = QwenError("下载失败 429：rate limit", 429, "rate limit")
        self.assertEqual(error.category, CATEGORY_THROTTLE)
        self.assertTrue(error.retryable)
        self.assertEqual(str(error), "下载失败 429：rate limit")


class InBandBodyTest(unittest.TestCase):
    """HTTP 200 里夹带错误码的那条路（client.request）也认账，认不出照旧。"""

    def _client_for(self, payload):
        def opener(request, timeout=None):
            return _Body(json.dumps(payload, ensure_ascii=False))

        return QwenClient(api_key=SECRET, base_url=QWEN_HOST, opener=opener, env_path=ENV_PATH)

    def test_in_band_arrearage(self):
        error = _raise_or_fail(self._client_for({"code": "Arrearage", "message": "in good standing"}))
        self.assertEqual(error.category, CATEGORY_BILLING)
        self.assertTrue(error.fatal)
        self.assertIn("QWEN_API_KEY", str(error))
        self.assertNotIn(SECRET, str(error))

    def test_in_band_unknown_code_keeps_old_copy(self):
        error = _raise_or_fail(self._client_for({"code": "Whatever", "message": "旧文案"}))
        self.assertEqual(str(error), "旧文案")
        self.assertEqual(error.category, "")


def _raise_or_fail(client):
    try:
        client.get_task("t-1")
    except QwenError as error:
        return error
    raise AssertionError("应该抛出 QwenError")


class ModelPreservesErrorTest(unittest.TestCase):
    def test_complete_reraises_qwen_error_with_its_judgements(self):
        error = QwenError(
            "千问账号欠费（QWEN_API_KEY → maas.qianwenaiapi.com，sha8=abcd1234）。",
            400,
            ARREARAGE_BODY,
            category=CATEGORY_BILLING,
        )

        def boom(kind, messages, **kwargs):
            raise error

        with patch("AI.qwen_api.graph.invoke_text", boom):
            with self.assertRaises(QwenError) as caught:
                LLMModel(client=object()).complete([{"role": "user", "content": "写个稿"}], "qwen3.8-flash", 100, 10)
        self.assertIs(caught.exception, error)
        self.assertTrue(caught.exception.fatal)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.status, 400)
        # 老 catching 代码不受影响：QwenError 本来就是 RuntimeError。
        self.assertTrue(isinstance(caught.exception, RuntimeError))

    def test_other_failures_still_wrap_as_before(self):
        def boom(kind, messages, **kwargs):
            raise ValueError("socket 断了")

        with patch("AI.qwen_api.graph.invoke_text", boom):
            with self.assertRaises(RuntimeError) as caught:
                LLMModel(client=object()).complete([{"role": "user", "content": "写个稿"}], "qwen3.8-flash", 100, 10)
        self.assertEqual(str(caught.exception), "文本请求失败：socket 断了")
        self.assertNotIsInstance(caught.exception, QwenError)


class NoLeakSweepTest(unittest.TestCase):
    """所有分类文案共用一条铁律：报错里不许出现密钥内容。"""

    def test_no_copy_contains_a_key_value(self):
        with patch.dict(os.environ, {"QWEN_API_KEY": SECRET, "DASHSCOPE_API_KEY": "dash-" + SECRET}):
            for status, body in ((400, ARREARAGE_BODY), (401, '{"code":"InvalidApiKey"}'), (404, MODEL_BODY), (429, THROTTLE_BODY), (400, '{"code":"?"}')):
                with self.subTest(status=status, body=body[:24]):
                    with self.assertRaises(QwenError) as caught:
                        _client(body, status).get_task("t-1")
                    self.assertNotIn(SECRET, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
