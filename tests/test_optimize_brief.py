"""brief.optimize: one sync LLM turn that rewrites the composer brief.

Offline by design (tests/offline_guard.py): the model call is faked by
patching end.ai_client.ask_text, the same seam stage_runner/script_review
use. Covers the happy path, empty input, the type extension point, fence
stripping, LLM failure -> RpcError, table dispatch, manifest, and the
front-end button wiring.
"""

import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import end.server as server

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "front"


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


class OptimizeBriefTest(unittest.TestCase):
    def _call(self, params, reply="明亮清透的优化正文"):
        with patch("end.ai_client.ask_text", return_value=reply) as ask:
            result = server.rpc_optimize_brief(params)
        return result, ask

    def test_returns_optimized_text_and_type(self):
        result, ask = self._call({"text": "  拍一个保温杯广告  "}, reply="优化后的正文")
        self.assertEqual(result, {"text": "优化后的正文", "type": "commercial"})
        ask.assert_called_once()
        messages = ask.call_args.args[0]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        # 用户 brief 去掉首尾空白后原样传给模型；system 封装优化原则。
        self.assertEqual(messages[1]["content"], "拍一个保温杯广告")
        system = messages[0]["content"]
        for keyword in ("商业广告", "明亮清透", "产品英雄镜头", "短镜快切", "景别", "构图", "保留", "slogan"):
            self.assertIn(keyword, system)
        self.assertIn("不要解释", system)

    def test_model_comes_from_config_not_hardcoded(self):
        _result, ask = self._call({"text": "拍一个广告"})
        # model="" 交给 AI 后端按配置解析（DEFAULT_MODEL / AIVIDEO_TEXT_MODEL）。
        self.assertEqual(ask.call_args.kwargs.get("model"), "")
        self.assertLessEqual(ask.call_args.kwargs.get("max_output_tokens"), 2000)
        # 前端 rpc 20s 超时：模型超时必须留有余量。
        self.assertLess(ask.call_args.kwargs.get("timeout"), 20)

    def test_empty_text_raises_clear_error_without_llm(self):
        for params in ({}, {"text": ""}, {"text": "   "}, None):
            with self.subTest(params=params):
                with patch("end.ai_client.ask_text") as ask:
                    with self.assertRaises(server.RpcError) as caught:
                        server.rpc_optimize_brief(params)
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(caught.exception.message, "先写几句想拍什么")
                ask.assert_not_called()

    def test_type_defaults_to_commercial_and_is_returned(self):
        result, _ask = self._call({"text": "拍一个广告"})
        self.assertEqual(result["type"], "commercial")
        result, _ask = self._call({"text": "拍一个广告", "type": "commercial"})
        self.assertEqual(result["type"], "commercial")

    def test_unknown_type_is_rejected_without_llm(self):
        with patch("end.ai_client.ask_text") as ask:
            with self.assertRaises(server.RpcError) as caught:
                server.rpc_optimize_brief({"text": "拍一个广告", "type": "artfilm"})
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("artfilm", caught.exception.message)
        ask.assert_not_called()

    def test_base_feasibility_prompt_present_for_every_type(self):
        for kind in ("commercial", "comic", "short_drama", "other"):
            with self.subTest(kind=kind):
                _result, ask = self._call({"text": "拍一个片子", "type": kind})
                system = ask.call_args.args[0][0]["content"]
                for keyword in ("AI 视频", "稳定兑现", "极长", "水雾", "精确走位", "短镜", "保留", "后期叠加"):
                    self.assertIn(keyword, system)

    def test_comic_type_appends_supplement(self):
        result, ask = self._call({"text": "拍一个漫剧", "type": "comic"})
        self.assertEqual(result["type"], "comic")
        system = ask.call_args.args[0][0]["content"]
        self.assertIn("漫剧", system)
        for keyword in ("漫画", "角色一致", "动态漫画", "参考图"):
            self.assertIn(keyword, system)
        self.assertIn(server._BRIEF_OPTIMIZE_BASE, system)

    def test_short_drama_type_appends_supplement(self):
        result, ask = self._call({"text": "拍一个短剧", "type": "short_drama"})
        self.assertEqual(result["type"], "short_drama")
        system = ask.call_args.args[0][0]["content"]
        self.assertIn("短剧", system)
        for keyword in ("真人写实", "反转", "正反打", "参考图"):
            self.assertIn(keyword, system)
        self.assertIn(server._BRIEF_OPTIMIZE_BASE, system)

    def test_other_type_uses_base_only_without_supplement(self):
        result, ask = self._call({"text": "拍一个片子", "type": "other"})
        self.assertEqual(result["type"], "other")
        system = ask.call_args.args[0][0]["content"]
        self.assertEqual(system, server._BRIEF_OPTIMIZE_BASE)
        self.assertNotIn("商业广告", system)
        self.assertNotIn("漫剧", system)
        self.assertNotIn("短剧", system)

    def test_strips_markdown_fences(self):
        for reply in ("```\n正文\n```", "```text\n正文\n```", "  ```\n正文\n```  "):
            with self.subTest(reply=reply):
                result, _ask = self._call({"text": "拍一个广告"}, reply=reply)
                self.assertEqual(result["text"], "正文")

    def test_strips_label_prefix_and_whitespace(self):
        result, _ask = self._call({"text": "拍一个广告"}, reply="优化后的brief：正文")
        self.assertEqual(result["text"], "正文")
        result, _ask = self._call({"text": "拍一个广告"}, reply="\n 正文 \n")
        self.assertEqual(result["text"], "正文")

    def test_multiline_body_keeps_inner_lines(self):
        result, _ask = self._call({"text": "拍一个广告"}, reply="```\n第一行\n第二行\n```")
        self.assertEqual(result["text"], "第一行\n第二行")

    def test_llm_failure_becomes_rpc_error(self):
        with patch("end.ai_client.ask_text", side_effect=RuntimeError("down")):
            with self.assertRaises(server.RpcError) as caught:
                server.rpc_optimize_brief({"text": "拍一个广告"})
        self.assertEqual(caught.exception.code, 502)
        self.assertIn("优化失败", caught.exception.message)
        self.assertIn("down", caught.exception.message)

    def test_empty_llm_reply_becomes_rpc_error(self):
        for reply in ("", "   ", "```\n```"):
            with self.subTest(reply=reply):
                with patch("end.ai_client.ask_text", return_value=reply):
                    with self.assertRaises(server.RpcError) as caught:
                        server.rpc_optimize_brief({"text": "拍一个广告"})
                self.assertEqual(caught.exception.code, 502)


class DispatchAndContractTest(unittest.TestCase):
    def test_table_entry_metadata(self):
        entry = server.METHODS["brief.optimize"]
        self.assertEqual(entry["audience"], "any")
        self.assertIsNone(entry["owner_param"])
        self.assertFalse(entry["admin_only"])
        self.assertFalse(entry["track"])
        self.assertTrue(callable(entry["handler"]))

    def test_dispatches_through_rpc_call(self):
        with patch("end.ai_client.ask_text", return_value="优化正文"):
            result = server.rpc_call("brief.optimize", {"text": "拍一个广告"})
        self.assertEqual(result, {"text": "优化正文", "type": "commercial"})

    def test_manifest_lists_brief_optimize(self):
        text = (FRONT / "methods.js").read_text(encoding="utf-8")
        match = re.search(r"const RPC_METHODS = (\{.*\});", text, re.S)
        self.assertIsNotNone(match)
        manifest = json.loads(match.group(1))
        self.assertEqual(
            manifest["brief.optimize"],
            {"audience": "any", "owner_param": None, "admin_only": False, "track": False},
        )


class FrontWiringTest(unittest.TestCase):
    def test_composer_has_optimize_button(self):
        html = (FRONT / "index.html").read_text(encoding="utf-8")
        match = re.search(r"<button[^>]*id=\"optimize-brief\"[^>]*>([^<]*)</button>", html)
        self.assertIsNotNone(match, "composer 里要有 #optimize-brief 按钮")
        self.assertIn('type="button"', match.group(0))
        self.assertEqual(match.group(1), "优化提示词")
        # 按钮在 composer-actions 内，与设置/发送并列（顺序：优化、设置、发送）。
        actions = html.index('class="composer-actions"')
        optimize = html.index('id="optimize-brief"')
        settings = html.index('id="settings-toggle"')
        send = html.index('id="send"')
        self.assertLess(actions, optimize)
        self.assertLess(optimize, settings)
        self.assertLess(settings, send)

    def test_app_js_calls_rpc_and_refills(self):
        text = (FRONT / "app.js").read_text(encoding="utf-8")
        self.assertIn('rpc("brief.optimize"', text)
        self.assertIn("type: kind", text)
        self.assertIn("#brief-type-menu", text)
        self.assertIn("setBriefValue(", text)
        self.assertIn("优化中…", text)
        self.assertIn("先写几句想拍什么", text)
        # 先点按钮弹菜单，选类型后才优化。
        self.assertIn("runBriefOptimize", text)
        self.assertIn("data-type", text)

    def test_composer_has_type_menu_with_other_last(self):
        html = (FRONT / "index.html").read_text(encoding="utf-8")
        match = re.search(r"<div[^>]*id=\"brief-type-menu\"[^>]*>(.*?)</div>", html, re.S)
        self.assertIsNotNone(match, "composer 里要有 #brief-type-menu 类型菜单")
        options = re.findall(r'<button[^>]*data-type="([^"]+)"[^>]*>([^<]*)</button>', match.group(1))
        self.assertEqual([v for v, _ in options], ["commercial", "comic", "short_drama", "other"])
        self.assertEqual(options[-1][1], "其他")
        labels = dict(options)
        self.assertEqual(labels["commercial"], "商业广告")
        self.assertEqual(labels["comic"], "漫剧")
        self.assertEqual(labels["short_drama"], "短剧")
        # 菜单默认隐藏，点击按钮后才出现。
        self.assertIn('id="brief-type-menu" class="brief-type-menu hidden"', html)

    def test_styles_cover_the_button(self):
        text = (FRONT / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".optimize-brief", text)
        self.assertIn(".optimize-brief:disabled", text)
        self.assertIn(".brief-type-menu", text)
        self.assertIn(".brief-optimize-wrap", text)


if __name__ == "__main__":
    unittest.main()