"""#2 text_ask 后端透传停止元数据回归。

text_ask 现在走 invoke_text("generate", ...) 并把停止元数据按
end/ai_client.py _COMPLETION_META 的键名回传：finish_reason /
incomplete_reason / response_status / input_tokens / output_tokens /
reasoning_tokens / response_error。invoke_text 的 status/error 在这里被映射
成 response_status/response_error，items/output 不进契约。

ask_text(return_meta=True) 只透传 _COMPLETION_META 里出现的键，
complete_review._review_cut 用 finish_reason=length /
incomplete_reason=max_output_tokens 精确判截断，无元数据时才退回
json_failure_kind 启发式。本文件把 invoke_text 换成假响应、把
end.ai_client.call 桥接到真实 text_ask，验证整条透传链离线可复现。
"""

import unittest
from unittest.mock import patch

from AI.api import text_ask
from end.ai_client import _COMPLETION_META
from end.script_review import complete_review, parse_issues, set_reviewer
from json_object import json_failure_kind


def _invoke_reply(output, **meta):
    """invoke_text 的原始返回形状（status/error 键），text_ask 负责映射。"""
    reply = {
        "output": output,
        "incomplete_reason": "",
        "finish_reason": "",
        "status": "",
        "output_tokens": 0,
        "input_tokens": 0,
        "reasoning_tokens": 0,
        "items": [],
        "error": "",
    }
    reply.update(meta)
    return reply


def _rpc_bridge(method, params=None, timeout=60):
    """ask_text 只发 text.ask；桥接到真实 text_ask，走真实 _COMPLETION_META 透传。"""
    assert method == "text.ask", "离线桥只接受 text.ask，收到 %r" % method
    return text_ask(params)


class TextAskMetaTest(unittest.TestCase):
    def test_returns_finish_reason_and_incomplete_reason(self):
        reply = _invoke_reply("角色", finish_reason="length", incomplete_reason="max_output_tokens")
        with patch("AI.qwen_api.graph.invoke_text", return_value=reply):
            result = text_ask({"messages": [{"role": "user", "content": "分类"}]})
        self.assertEqual(result["text"], "角色")
        self.assertEqual(result["finish_reason"], "length")
        self.assertEqual(result["incomplete_reason"], "max_output_tokens")

    def test_keys_are_exactly_text_plus_completion_meta(self):
        with patch("AI.qwen_api.graph.invoke_text", return_value=_invoke_reply("x")):
            result = text_ask({"messages": [{"role": "user", "content": "问"}]})
        self.assertEqual(set(result), {"text"} | set(_COMPLETION_META))
        # invoke_text 的原始键不能泄漏进契约。
        for leaked in ("output", "status", "error", "items"):
            self.assertNotIn(leaked, result)

    def test_maps_status_and_error_onto_completion_meta_names(self):
        reply = _invoke_reply(
            "半截",
            status="incomplete",
            error="budget",
            input_tokens=11,
            output_tokens=22,
            reasoning_tokens=33,
        )
        with patch("AI.qwen_api.graph.invoke_text", return_value=reply):
            result = text_ask({"messages": [{"role": "user", "content": "问"}]})
        self.assertEqual(result["response_status"], "incomplete")
        self.assertEqual(result["response_error"], "budget")
        self.assertEqual(result["input_tokens"], 11)
        self.assertEqual(result["output_tokens"], 22)
        self.assertEqual(result["reasoning_tokens"], 33)

    def test_strips_text_and_defaults_missing_meta(self):
        with patch("AI.qwen_api.graph.invoke_text", return_value=_invoke_reply("  角色  ")):
            result = text_ask({"messages": [{"role": "user", "content": "分类"}]})
        self.assertEqual(result["text"], "角色")
        self.assertEqual(result["finish_reason"], "")
        self.assertEqual(result["incomplete_reason"], "")
        self.assertEqual(result["output_tokens"], 0)

    def test_passes_generate_kind_budget_and_normalized_model(self):
        with patch("AI.qwen_api.graph.invoke_text", return_value=_invoke_reply("好")) as invoke:
            text_ask({
                "messages": [{"role": "user", "content": "问"}],
                "model": "other",
                "timeout": 90,
                "max_output_tokens": 4000,
            })
        args, kwargs = invoke.call_args
        self.assertEqual(args[0], "generate")
        self.assertEqual(kwargs["model"], "qwen3.8-flash")
        self.assertEqual(kwargs["timeout"], 90.0)
        self.assertEqual(kwargs["max_output_tokens"], 4000)

    def test_empty_messages_still_raises(self):
        with self.assertRaises(ValueError):
            text_ask({"messages": []})


class ReviewPreciseTruncationChainTest(unittest.TestCase):
    """真实 text_ask → 真实 ask_text 透传 → complete_review._review_cut。"""

    def tearDown(self):
        set_reviewer(None)

    def test_length_meta_retries_text_the_heuristic_would_pass(self):
        # “不是json” 是 no_object，启发式不会重试；finish_reason=length 必须精确触发重试。
        self.assertEqual(json_failure_kind("不是json"), "no_object")
        self.assertIsNone(parse_issues("不是json"))
        report = '{"issues":[]}'
        replies = [
            _invoke_reply("不是json", finish_reason="length"),
            _invoke_reply(report, finish_reason="stop"),
        ]
        with patch("AI.qwen_api.graph.invoke_text", side_effect=replies) as invoke, \
                patch("end.ai_client.call", side_effect=_rpc_bridge):
            result = complete_review([{"role": "user", "content": "审查"}])
        self.assertEqual(result, report)
        self.assertEqual(invoke.call_count, 2)
        self.assertEqual(invoke.call_args_list[0].kwargs["max_output_tokens"], 4000)
        self.assertEqual(invoke.call_args_list[1].kwargs["max_output_tokens"], 16000)

    def test_incomplete_reason_alone_retries_through_the_chain(self):
        report = '{"issues":[]}'
        replies = [
            _invoke_reply("不是json", incomplete_reason="max_output_tokens"),
            _invoke_reply(report),
        ]
        with patch("AI.qwen_api.graph.invoke_text", side_effect=replies) as invoke, \
                patch("end.ai_client.call", side_effect=_rpc_bridge):
            self.assertEqual(complete_review([{"role": "user", "content": "审查"}]), report)
        self.assertEqual(invoke.call_count, 2)

    def test_without_meta_the_same_text_is_not_retried(self):
        # 对照组：同样的“不是json”，没有停止元数据时启发式放行，只调一次。
        with patch("AI.qwen_api.graph.invoke_text", return_value=_invoke_reply("不是json")) as invoke, \
                patch("end.ai_client.call", side_effect=_rpc_bridge):
            self.assertEqual(complete_review([{"role": "user", "content": "审查"}]), "不是json")
        self.assertEqual(invoke.call_count, 1)

    def test_still_cut_after_retry_raises_truncation_error(self):
        reply = _invoke_reply("不是json", finish_reason="length")
        with patch("AI.qwen_api.graph.invoke_text", return_value=reply) as invoke, \
                patch("end.ai_client.call", side_effect=_rpc_bridge):
            with self.assertRaises(RuntimeError) as caught:
                complete_review([{"role": "user", "content": "审查"}])
        self.assertIn("截断", str(caught.exception))
        self.assertEqual(invoke.call_count, 2)

    def test_parseable_report_with_length_meta_is_not_retried(self):
        report = '{"issues":[]}'
        with patch("AI.qwen_api.graph.invoke_text", return_value=_invoke_reply(report, finish_reason="length")) as invoke, \
                patch("end.ai_client.call", side_effect=_rpc_bridge):
            self.assertEqual(complete_review([{"role": "user", "content": "审查"}]), report)
        self.assertEqual(invoke.call_count, 1)


if __name__ == "__main__":
    unittest.main()