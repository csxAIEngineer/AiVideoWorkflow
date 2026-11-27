"""SF-05: one shared JSON-object parser, and stop metadata on ask_text.

The worker stays lenient (first object, trailing text ignored); the repair
graph and the semantic review stay strict (the whole reply is one object).
Control-character repair is opt-in. Truncation is classified, never a pass.
"""

import json
import unittest
from unittest.mock import patch

from json_object import (
    escape_controls_in_strings,
    json_failure_kind,
    parse_json_object,
    strip_fence,
)
from tests.offline_guard import install, uninstall

# Captured before offline_guard replaces the module attribute, so the meta
# test can exercise the real client with a faked RPC call.
from end.ai_client import ask_text as _real_ask_text


def setUpModule():
    install()


def tearDownModule():
    uninstall()


class StripFenceTest(unittest.TestCase):
    def test_fence_variants(self):
        body = '{"a":1}'
        for raw in (body, "```json\n" + body + "\n```", "```\n" + body + "\n```", "```" + body + "```"):
            self.assertEqual(strip_fence(raw), body, raw)
        self.assertEqual(strip_fence("  ```json\n" + body + "\n```  "), body)
        self.assertEqual(strip_fence(" plain text "), "plain text")
        self.assertEqual(strip_fence(None), "")


class ParseJsonObjectTest(unittest.TestCase):
    def test_lenient_mode_ignores_trailing_text(self):
        self.assertEqual(parse_json_object('前言 {"a":1} 尾巴'), {"a": 1})
        self.assertEqual(parse_json_object('{"a":1}{"b":2}'), {"a": 1})

    def test_strict_mode_requires_the_whole_reply(self):
        self.assertEqual(parse_json_object('{"a":1}', strict=True), {"a": 1})
        self.assertIsNone(parse_json_object('{"a":1} 尾巴', strict=True))
        self.assertIsNone(parse_json_object('前言 {"a":1}', strict=True))

    def test_dict_passes_through_and_bad_bodies_are_none(self):
        self.assertEqual(parse_json_object({"a": 1}), {"a": 1})
        for raw in (None, "", "没有花括号", "[1,2]", '"字符串"', "{坏的"):
            self.assertIsNone(parse_json_object(raw), raw)
            self.assertIsNone(parse_json_object(raw, strict=True), raw)

    def test_control_repair_is_opt_in(self):
        raw = '{"text":"甲说\n好"}'
        self.assertIsNone(parse_json_object(raw, strict=True))
        self.assertEqual(parse_json_object(raw, strict=True, repair_controls=True), {"text": "甲说\n好"})
        self.assertIsNone(parse_json_object(raw))
        self.assertEqual(parse_json_object(raw, repair_controls=True), {"text": "甲说\n好"})

    def test_escape_keeps_already_escaped_quotes(self):
        raw = '{"text":"她说\\"好\\""}'
        self.assertEqual(escape_controls_in_strings(raw), raw)
        self.assertEqual(json.loads(raw)["text"], '她说"好"')


class FailureKindTest(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(json_failure_kind('{"a":1}'), "ok")
        self.assertEqual(json_failure_kind(""), "empty")
        self.assertEqual(json_failure_kind("普通文本"), "no_object")
        self.assertEqual(json_failure_kind('{"a":'), "truncated")
        self.assertEqual(json_failure_kind('{"a":"未写完'), "truncated")
        self.assertEqual(json_failure_kind('{"a":1,}'), "invalid")
        self.assertEqual(json_failure_kind("[1,2]"), "no_object")
        self.assertEqual(json_failure_kind('{"a":[1,2]}'), "ok")
        self.assertEqual(json_failure_kind("```json\n{\"a\":\n```"), "truncated")


class WorkerAndRepairReuseTest(unittest.TestCase):
    def test_worker_extract_stays_lenient(self):
        from Agents.worker import extract_json_object, strip_fence as worker_strip

        self.assertEqual(extract_json_object('```json\n{"verdict":"accept"}\n``` 尾巴'), {"verdict": "accept"})
        self.assertEqual(extract_json_object('{"a":1} 尾巴'), {"a": 1})
        self.assertIsNone(extract_json_object("不是json"))
        self.assertIsNone(extract_json_object("[1,2]"))
        self.assertEqual(worker_strip("```\n{\"a\":1}\n```"), '{"a":1}')

    def test_repair_object_stays_strict_and_gains_repair(self):
        from AI.qwen_api.script_repair_graph import _object

        self.assertEqual(_object('{"script":"稿"}'), {"script": "稿"})
        self.assertEqual(_object('```json\n{"script":"稿"}\n```'), {"script": "稿"})
        self.assertIsNone(_object('{"script":"稿"} 尾巴'))
        self.assertIsNone(_object("不是json"))
        self.assertEqual(_object('{"script":"甲说\n好"}'), {"script": "甲说\n好"})


class AskTextMetaTest(unittest.TestCase):
    def test_default_return_is_still_stripped_text(self):
        with patch("end.ai_client.call", return_value={"text": " 正文 ", "finish_reason": "stop"}):
            self.assertEqual(_real_ask_text([{"role": "user", "content": "问"}]), "正文")

    def test_return_meta_exposes_stop_fields(self):
        result = {
            "text": "半截稿",
            "finish_reason": "length",
            "incomplete_reason": "max_output_tokens",
            "output_tokens": 2500,
        }
        with patch("end.ai_client.call", return_value=result):
            payload = _real_ask_text([{"role": "user", "content": "问"}], return_meta=True)
        self.assertEqual(payload["text"], "半截稿")
        self.assertEqual(payload["finish_reason"], "length")
        self.assertEqual(payload["incomplete_reason"], "max_output_tokens")
        self.assertEqual(payload["output_tokens"], 2500)

    def test_return_meta_without_backend_meta_yields_text_only(self):
        with patch("end.ai_client.call", return_value={"text": "正文"}):
            payload = _real_ask_text([{"role": "user", "content": "问"}], return_meta=True)
        self.assertEqual(payload, {"text": "正文"})
        with patch("end.ai_client.call", return_value="纯文本"):
            self.assertEqual(_real_ask_text([], return_meta=True), {"text": "纯文本"})
            self.assertEqual(_real_ask_text([]), "纯文本")


if __name__ == "__main__":
    unittest.main()
