"""#2 语义审查 token 截断回归。

旧预算 1800 token 会把长 issues 报告切断：parse_issues 判非 JSON → failed →
整轮返修多花一轮调用。现在 complete_review 走 critic 预算（4000，参考
Agents/text.py _BUDGET），并用 ask_text(return_meta=True) 的停止元数据
（finish_reason=length / incomplete_reason=max_output_tokens）检测截断；
后端不带元数据时退回共享截断分类器 json_failure_kind。截断报告在同一同步
调用内用 generator 预算（16000）重试一次，仍截断才报错。返回类型仍是 str，
_REVIEWER 注入契约不变。
"""

import json
import unittest
from unittest.mock import patch

from end.script_review import (
    complete_review,
    parse_issues,
    review_script_text,
    set_reviewer,
)
from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


def _issue(index):
    return {
        "location": "第%d场" % index,
        "evidence": "甲把信交给乙，乙并不知道信的内容，甲也没有说明动机。" * 2,
        "category": "causal",
        "severity": "block",
        "reason": "因果链在第%d场断裂：甲的动机没有铺垫，乙的反应缺少依据。" % index,
        "owner": "script",
        "revision": "只补第%d场的动机铺垫，不要重写全文。" % index,
    }


def _long_report(count=24):
    return json.dumps({"issues": [_issue(i) for i in range(1, count + 1)]}, ensure_ascii=False)


# 在第一个字符串值中间切断，模拟 1800 token 预算下的半截报告
# （未闭合字符串是共享分类器认定的截断签名）。
def _cut(raw):
    marker = '"evidence": "'
    pos = raw.find(marker)
    return raw[: pos + len(marker) + 12]


class ReviewBudgetTest(unittest.TestCase):
    def tearDown(self):
        set_reviewer(None)

    def test_production_uses_the_critic_budget_and_returns_str(self):
        report = '{"issues":[]}'
        with patch("end.ai_client.ask_text", return_value={"text": report, "finish_reason": "stop"}) as ask:
            result = complete_review([{"role": "user", "content": "审查"}])
        self.assertIsInstance(result, str)
        self.assertEqual(result, report)
        self.assertEqual(ask.call_count, 1)
        kwargs = ask.call_args.kwargs
        self.assertEqual(kwargs["max_output_tokens"], 4000)
        self.assertEqual(kwargs["timeout"], 180)
        self.assertTrue(kwargs["return_meta"])

    def test_long_report_passes_through_untruncated(self):
        report = _long_report()
        self.assertGreater(len(report), 5000)  # 远超旧 1800 token 预算的体量
        with patch("end.ai_client.ask_text", return_value={"text": report, "finish_reason": "stop"}) as ask:
            result = complete_review([{"role": "user", "content": "审查"}])
        self.assertEqual(result, report)
        issues = parse_issues(result)
        self.assertEqual(len(issues), 24)
        self.assertEqual(ask.call_count, 1)

    def test_reviewer_injection_still_returns_str_without_a_call(self):
        set_reviewer(lambda _messages: '{"issues":[]}')
        with patch("end.ai_client.ask_text", side_effect=AssertionError("offline")) as ask:
            self.assertEqual(complete_review([]), '{"issues":[]}')
        self.assertEqual(ask.call_count, 0)

    def test_plain_str_backend_reply_stays_compatible(self):
        with patch("end.ai_client.ask_text", return_value='{"issues":[]}'):
            self.assertEqual(complete_review([]), '{"issues":[]}')


class ReviewTruncationTest(unittest.TestCase):
    def tearDown(self):
        set_reviewer(None)

    def test_meta_length_triggers_one_generator_budget_retry(self):
        report = _long_report()
        cut = _cut(report)
        replies = [
            {"text": cut, "finish_reason": "length", "incomplete_reason": "max_output_tokens"},
            {"text": report, "finish_reason": "stop"},
        ]
        messages = [{"role": "user", "content": "审查"}]
        with patch("end.ai_client.ask_text", side_effect=replies) as ask:
            result = complete_review(messages)
        self.assertEqual(result, report)
        self.assertEqual(len(parse_issues(result)), 24)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(ask.call_args_list[0].kwargs["max_output_tokens"], 4000)
        self.assertEqual(ask.call_args_list[1].kwargs["max_output_tokens"], 16000)
        self.assertEqual(ask.call_args_list[1].args[0], messages)

    def test_truncation_without_backend_meta_uses_the_shared_classifier(self):
        # 现网 text.ask 只回 {"text": ...}：没有停止元数据也要认出半截 JSON。
        report = _long_report()
        replies = [{"text": _cut(report)}, {"text": report}]
        with patch("end.ai_client.ask_text", side_effect=replies) as ask:
            result = complete_review([{"role": "user", "content": "审查"}])
        self.assertEqual(result, report)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(ask.call_args_list[1].kwargs["max_output_tokens"], 16000)

    def test_incomplete_reason_alone_also_triggers_the_retry(self):
        report = _long_report()
        replies = [
            {"text": _cut(report), "incomplete_reason": "max_output_tokens"},
            {"text": report},
        ]
        with patch("end.ai_client.ask_text", side_effect=replies) as ask:
            self.assertEqual(complete_review([]), report)
        self.assertEqual(ask.call_count, 2)

    def test_still_cut_after_retry_is_a_truncation_error_not_a_pass(self):
        cut = _cut(_long_report())
        with patch("end.ai_client.ask_text", return_value={"text": cut, "finish_reason": "length"}) as ask:
            with self.assertRaises(RuntimeError) as caught:
                complete_review([])
        self.assertIn("截断", str(caught.exception))
        self.assertEqual(ask.call_count, 2)

    def test_cut_report_does_not_burn_a_repair_round(self):
        # 整条审查链路：截断在 complete_review 内重试成功，row 一次调用就拿到
        # 完整报告（attempts=1），不再 failed→返修多花一轮。
        report = _long_report()
        replies = [{"text": _cut(report)}, {"text": report}]
        with patch("end.ai_client.ask_text", side_effect=replies):
            row = review_script_text("甲在车站等车。", "只有这一集的事")
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(len(row["issues"]), 24)
        self.assertEqual(row["attempts"], 1)

    def test_persistent_truncation_records_a_truncation_reason(self):
        cut = _cut(_long_report())
        with patch("end.ai_client.ask_text", return_value={"text": cut}):
            row = review_script_text("甲在车站等车。", "只有这一集的事")
        self.assertEqual(row["status"], "failed")
        self.assertIn("截断", row["reason"])
        self.assertNotEqual(row["status"], "passed")

    def test_parseable_report_with_length_meta_is_not_retried(self):
        report = '{"issues":[]}'
        with patch("end.ai_client.ask_text", return_value={"text": report, "finish_reason": "length"}) as ask:
            self.assertEqual(complete_review([]), report)
        self.assertEqual(ask.call_count, 1)

    def test_bad_json_without_truncation_is_not_retried(self):
        with patch("end.ai_client.ask_text", return_value={"text": "不是json"}) as ask:
            self.assertEqual(complete_review([]), "不是json")
        self.assertEqual(ask.call_count, 1)

    def test_empty_reply_is_not_retried(self):
        with patch("end.ai_client.ask_text", return_value={"text": ""}) as ask:
            self.assertEqual(complete_review([]), "")
        self.assertEqual(ask.call_count, 1)


if __name__ == "__main__":
    unittest.main()
