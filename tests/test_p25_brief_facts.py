# -*- coding: utf-8 -*-
"""P2.5 收尾（``docs/route-pack-skill-schema.md`` §15 的 F2 + F3）：路线事实进**每一个**入口。

实测漏了两个入口、留了一个会误导模型的旧标签（证据项目
``data/web_projects/74ac448e7c78`` = wan3-30、``data/web_projects/e2dd8f5027f8`` = happywan-45，
trace 里「本路线能力」在 P1 剧本与 P1 返修出现 0 次）：

  F2 · 能力卡没进 P1 剧本简报，也没进返修简报
      → 本文件钉 ①P1 剧本（含 P0 赛道分流）带卡、②返修简报带卡且**幂等**。
  F3 · 锁说明写着「出镜：MiniMax H3」，与所选路线无关，模型真把它当事实复述
      → 本文件钉 ③happywan-45 的锁说明出现 HappyWan、**不出现** MiniMax；
        ④认不出包时写「未选定」，不回落任何厂商名。

纯本地：不联网、不打模型。
"""

import importlib
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 与现网两份 locks.json 同形（``route`` 是**裸字符串**，不是 {pack: …}；身份判定走
# locks._route_identity 的那条 elif）。
HAPPYWAN = {"model": "h3", "route": "happywan-45", "track": "1", "source": "1",
            "aspect": "9:16", "duration_seconds": 45, "seams": [], "material_mode": "M2",
            "style_look": "冷调 · 玻璃幕墙 · 手绘人物+3D 背景混合", "combat": "R2"}
WAN3 = {"model": "h3", "route": "wan3-30", "track": "1", "source": "1",
        "aspect": "9:16", "duration_seconds": 30, "seams": [], "material_mode": "M2",
        "style_look": "2D中式水墨氛围 · 干净线条 · 留白 · 淡雅", "combat": "R2"}
# 旧锁值 ``2.0`` 是 seedance-prompts 的 ``duration_variants`` 收窄档：包口径 30、生效 15。
# 这份夹具**不带 route**，因为 ``locks._unit_entry`` 明确「跨包不收窄」
# （route.pack 指 wan3-30 而 model 留着 2.0 = 以那条包为准，不收窄到 15）。
SEEDANCE = {"model": "2.0", "track": "1", "source": "1", "aspect": "9:16",
            "duration_seconds": 60, "seams": [], "material_mode": "M1", "combat": "none"}
VENDOR_TOKENS = ("MiniMax", "minimax", "万相", "即梦", "Seedance", "seedance", "H3", "海螺")


def _locks(source):
    return dict(source)


class CapabilityCardEntryTest(unittest.TestCase):
    """F2：三个入口都带上同一张卡，且一份提示词里只出现一次。"""

    @classmethod
    def setUpClass(cls):
        cls.sr = importlib.import_module("end.stage_runner")
        cls.tmp = tempfile.mkdtemp()

    def setUp(self):
        self.sr.set_brief_locks({}, "feed")

    def tearDown(self):
        self.sr.set_brief_locks({}, "feed")

    def _assert_single_section(self, text):
        sections = self.sr.capability_card_sections(text)
        self.assertEqual(text.count(self.sr.CAPABILITY_ANCHOR), len(sections),
                         "锚点出现次数与小节数不一致（切节逻辑漏了或多切了）")
        self.assertEqual(len(sections), 1, "卡应当出现且只出现一次")
        for _start, _end, section in sections:
            self.assertTrue(all(line.startswith(("- ", self.sr.CAPABILITY_ANCHOR))
                                for line in section.splitlines()),
                            "卡的小节形状被改坏了：%r" % section.splitlines()[:2])

    # ---------------------------------------------------------------- ① P1 剧本
    def test_p1_script_brief_carries_the_card(self):
        for name in ("_script_suite_brief", "_script_brief"):
            builder = getattr(self.sr, name)
            with self.subTest(builder=name):
                if name == "_script_suite_brief":
                    brief = builder({"brief": "雨夜"}, self.tmp, _locks(WAN3), "", {})
                else:
                    brief = builder({"brief": "雨夜"}, self.tmp, _locks(WAN3), "", {},
                                    "5", "上一步正文")
                self.assertIn(self.sr.CAPABILITY_ANCHOR, brief, "%s 的剧本简报没挂能力卡" % name)
                self._assert_single_section(brief)
                # 剧本阶段真正要的判据：总时长 ↔ 段数关系（不是裸的「不超过该模型上限」）。
                self.assertIn("单段时长窗 2–30 秒", brief)
                head = brief.split(self.sr.CAPABILITY_ANCHOR, 1)[0]
                self.assertTrue(head.endswith("\n\n"), "卡不是独立小节（前面没空行）")

    def test_p1_script_brief_numbers_follow_the_route(self):
        brief = self.sr._script_suite_brief({"brief": "x"}, self.tmp, _locks(HAPPYWAN), "", {})
        self.assertIn("单段时长窗 2–45 秒", brief)
        self.assertNotIn("单段时长窗 2–30", brief, "卡还在按默认包说话")

    def test_p0_route_brief_carries_the_card(self):
        """赛道分流写 ``_内部_/路线.md``，而 F3 的复述事故正出在这份文件上 → 它也要有事实。"""
        runner = self.sr
        seen = {}
        original = runner._write_model

        def fake(write_model, brief, pack, **kwargs):
            del write_model, pack, kwargs
            seen["brief"] = brief
            return {"text": "路线说明"}

        runner._write_model = fake
        try:
            runner._write_route({"brief": "x", "progress": {}}, self.tmp, _locks(HAPPYWAN), "", None)
        finally:
            runner._write_model = original
        brief = seen["brief"]
        self.assertIn(runner.CAPABILITY_ANCHOR, brief)
        self._assert_single_section(brief)
        self.assertIn("单段上限 45", brief)

    # ------------------------------------------------------------------ ② 返修
    def test_script_repair_brief_carries_the_card(self):
        from extensibility import Failure, compose_repair_brief

        repair = compose_repair_brief([
            Failure("storyboard", "S3", "出场名单缺「主角」", scope="EP001-SC01",
                    fix_hint="把说话人加进出场名单"),
        ])
        brief = self.sr._script_suite_brief({"brief": "x"}, self.tmp, _locks(WAN3), "",
                                            {"repair": repair})
        self.assertIn(self.sr.CAPABILITY_ANCHOR, brief)
        self._assert_single_section(brief)
        # 失败项与卡并存且互不覆盖：先「只改点名的条目」+ 失败清单，卡排在**末尾的结构位**。
        self.assertIn("机检没过。只改点名的条目，原文不要重写。", brief)
        self.assertIn("出场名单缺「主角」", brief)
        self.assertLess(brief.index("出场名单缺「主角」"), brief.index(self.sr.CAPABILITY_ANCHOR),
                        "卡挤在失败项中间了（应当挂在末尾固定锚点小节）")

    def test_worker_revision_brief_carries_the_card(self):
        from Agents.worker import revision_brief

        self.sr.set_brief_locks(_locks(HAPPYWAN), "feed")
        machine = {"errors": ["FAIL: H1 单元 1 缺分镜"], "warnings": ["WARN: H9"]}
        critic = {"verdict": "revise", "issues": [
            {"severity": "blocking", "target": "单元 1", "detail": "画面没有正文"}]}
        for stage in ("feed", "storyboard", "script"):
            with self.subTest(stage=stage):
                text = revision_brief(stage, "任务：提示词封装", "上一稿正文", critic, machine)
                self.assertIn(self.sr.CAPABILITY_ANCHOR, text,
                              "%s 的返修简报没有路线事实" % stage)
                self._assert_single_section(text)
                head = text.splitlines()[0]
                want = "任务：提示词封装" if stage == "script" else "任务：建议修补"
                self.assertEqual(head, want, "返修简报的头部被挪走了")
                if stage == "script":
                    # 剧本返修把任务行提到最前（既有行为），修补标记紧随其后。
                    self.assertEqual(text.split("\n\n")[1], "任务：建议修补")
                self.assertLess(text.index("机检失败与警告"), text.index(self.sr.CAPABILITY_ANCHOR),
                                "卡插进了失败项与报告之间")
                self.assertIn("单段上限 45", text)

    def test_seam_repair_stays_out_of_this_batch(self):
        from Agents.worker import revision_brief

        self.sr.set_brief_locks(_locks(HAPPYWAN), "seam")
        text = revision_brief("seam", "任务：段缝", "稿", {"issues": []}, {"errors": ["FAIL: 条数不对"]})
        self.assertNotIn(self.sr.CAPABILITY_ANCHOR, text, "seam 的卡归属还没裁决，别顺手挂")

    def test_feed_repair_has_no_hardcoded_seconds(self):
        """旧措辞「超过 30 秒就钳成 30」与卡（45 / 15）同时在场 = 一份提示词两个数。"""
        from Agents.worker import revision_brief

        self.sr.set_brief_locks(_locks(HAPPYWAN), "feed")
        text = revision_brief("feed", "任务：提示词封装", "稿", {"issues": []}, {"errors": ["FAIL: 时长"]})
        self.assertNotIn("钳成 30", text)
        self.assertIn("见本节末尾「本路线能力」", text)

    # ---------------------------------------------------------------- 幂等
    def test_injection_is_idempotent(self):
        text = self.sr.stage_instruction("storyboard", _locks(WAN3))
        once = self.sr._with_capability_card(text, _locks(WAN3), "storyboard")
        self.assertEqual(once, text, "已含锚点时不该重排原文")
        twice = self.sr._with_capability_card(once, _locks(WAN3), "storyboard")
        self.assertEqual(twice, once)
        self.assertEqual(twice.count(self.sr.CAPABILITY_ANCHOR), 1)
        for _ in range(4):
            twice = self.sr._with_capability_card(twice, _locks(HAPPYWAN), "storyboard")
        self.assertEqual(twice.count(self.sr.CAPABILITY_ANCHOR), 1,
                         "重复注入把卡叠成了多张 —— 契约就是「已含锚点 = 原样返回」，"
                         "两份不同数的卡由出口那层（route_card_messages）拦下")

    def test_attach_route_card_is_idempotent_too(self):
        self.sr.set_brief_locks(_locks(WAN3), "feed")
        first = self.sr.attach_route_card("任务：建议修补\n阶段：feed", "feed")
        second = self.sr.attach_route_card(first, "feed")
        self.assertEqual(first, second)
        self.assertEqual(second.count(self.sr.CAPABILITY_ANCHOR), 1)

    def test_collapse_keeps_one_card_per_prompt(self):
        self.sr.set_brief_locks(_locks(WAN3), "feed")
        from Agents.worker import revision_brief

        opening = self.sr.stage_instruction("feed", _locks(WAN3))
        repair = revision_brief("feed", "任务：提示词封装", "稿", {"issues": []},
                                {"errors": ["FAIL: H1"]})
        composed = "\n\n".join((opening, "只改点名的失败项", repair, repair))
        self.assertGreater(composed.count(self.sr.CAPABILITY_ANCHOR), 1)
        out = self.sr.collapse_capability_cards(composed)
        self.assertEqual(out.count(self.sr.CAPABILITY_ANCHOR), 1)
        self.assertIn("只改点名的失败项", out, "去重把失败项一起吃掉了")
        self.assertIn("单段时长窗", out)
        self.assertNotIn("\n\n\n", out, "删完剩下多空行")

    def test_collapse_raises_on_two_different_numbers(self):
        text = ("简报\n\n%s\n- 单段上限 30 秒\n\n中段\n\n%s\n- 单段上限 45 秒\n"
                % (self.sr.CAPABILITY_ANCHOR, self.sr.CAPABILITY_ANCHOR))
        with self.assertRaises(self.sr.RouteNumberConflict):
            self.sr.collapse_capability_cards(text)

    def test_glued_anchors_still_count_as_two_sections(self):
        """两张卡之间没有空行（模型回显锚点的那种形状）也必须认出来。"""
        a = self.sr.CAPABILITY_ANCHOR
        text = "简报\n%s\n- 单段上限 30 秒\n%s\n- 单段上限 45 秒\n尾行\n" % (a, a)
        self.assertEqual(len(self.sr.capability_card_sections(text)), 2)
        with self.assertRaises(self.sr.RouteNumberConflict):
            self.sr.collapse_capability_cards(text)
        same = "简报\n%s\n- 单段上限 30 秒\n%s\n- 单段上限 30 秒\n尾行\n" % (a, a)
        out = self.sr.collapse_capability_cards(same)
        self.assertEqual(out.count(a), 1)
        self.assertIn("尾行", out)
        self.assertIn("简报", out)

    def test_worker_exit_dedupes_and_backfills(self):
        self.sr.set_brief_locks(_locks(HAPPYWAN), "feed")
        messages = [
            {"role": "system", "content": "技能原文（不动）"},
            {"role": "user", "content": "简报\n\n%s\n- 单段上限 45 秒\n\n再一份\n\n%s\n- 单段上限 45 秒\n"
                                        % (self.sr.CAPABILITY_ANCHOR, self.sr.CAPABILITY_ANCHOR)},
        ]
        out = self.sr.route_card_messages(messages, stage="feed")
        self.assertEqual(out[0]["content"], "技能原文（不动）", "system 里不该出现卡")
        self.assertEqual(out[1]["content"].count(self.sr.CAPABILITY_ANCHOR), 1)
        bare = self.sr.route_card_messages([{"role": "user", "content": "只有失败项"}], stage="feed")
        self.assertIn(self.sr.CAPABILITY_ANCHOR, bare[0]["content"],
                      "director / critic 的返修消息里没有首稿简报，卡得从出口补回去")
        self.assertEqual(bare[0]["content"].count(self.sr.CAPABILITY_ANCHOR), 1)


class WorkerLoopPromptTest(unittest.TestCase):
    """端到端：真 worker 回路（含返修轮）每一条 user 提示词里卡**恰好一张**。

    走 ``_worker_complete`` 这个出口，所以 generator 拼装时把「首稿简报 + 返修段」叠在
    同一条消息里也只剩一张；director 与 critic 的返修消息里没有首稿简报，卡由出口补。
    """

    @classmethod
    def setUpClass(cls):
        cls.sr = importlib.import_module("end.stage_runner")

    def setUp(self):
        self.sr.set_brief_locks(_locks(WAN3), "storyboard")

    def tearDown(self):
        self.sr.set_brief_locks({}, "feed")

    def test_every_worker_prompt_carries_exactly_one_card(self):
        import json
        from unittest.mock import patch

        board = "\n".join((
            "## 段 1", "本段要验什么：雨巷", "风险提示：无", "故事板提示词：30 秒",
            "第 1 格：谁在哪：她，身体朝哪：前，视线看哪：巷口，在做什么：走，镜头在哪：低机位，光从哪来：霓虹",
            "## 段 2", "本段要验什么：山道", "风险提示：无", "故事板提示词：30 秒",
            "第 1 格：谁在哪：她，身体朝哪：上，视线看哪：山顶，在做什么：爬，镜头在哪：俯，光从哪来：晨光",
            "预演故事板：段1~段2 ✅",
        ))
        seen = []

        def fake_node(role, messages, model=None, trace_prompts=""):
            del model, trace_prompts
            seen.append((role, [dict(item) for item in messages]))
            if role == "critic":
                return json.dumps({"verdict": "accept", "issues": []}, ensure_ascii=False)
            return json.dumps({"storyboard": board}, ensure_ascii=False)

        project = {"model": "qwen3.8-flash", "template": "short-drama-director", "progress": {}}
        complete = self.sr._worker_complete(project, tempfile.mkdtemp(), None, "")
        with patch("end.ai_client.complete_node", side_effect=fake_node):
            from Agents.workers.storyboard import run_storyboard_loop

            run_storyboard_loop(
                "剧本正文：雨巷相遇，转山道。",
                locks=_locks(WAN3),
                opening="任务：分镜\n\n剧本：\n她推门。\n\n%s\n- 单段上限 30 秒" % self.sr.CAPABILITY_ANCHOR,
                max_attempts=2,
                complete=complete,
                checker=lambda text, state: {"ok": False, "errors": ["FAIL: 缺六问"], "warnings": []},
            )
        self.assertTrue(seen, "回路一次都没调用模型")
        roles = [role for role, _items in seen]
        self.assertIn("director", roles)
        self.assertIn("critic", roles)
        self.assertGreater(roles.count("director"), 1, "没跑到返修轮，这条断言就成了空壳")
        for role, messages in seen:
            for item in messages:
                count = str(item.get("content") or "").count(self.sr.CAPABILITY_ANCHOR)
                if item.get("role") == "system":
                    self.assertEqual(count, 0, "system 里不该出现卡（%s）" % role)
                    continue
                self.assertEqual(count, 1, "%s 的 user 提示词里卡出现了 %d 次" % (role, count))


class LockBriefRouteProjectionTest(unittest.TestCase):
    """F3：出镜锁说明改成包投影；内部路由键与给人看的说明分家。"""

    @classmethod
    def setUpClass(cls):
        cls.locks = importlib.import_module("locks")

    def _line(self, source, prefix):
        for line in self.locks.lock_brief(_locks(source)).splitlines():
            if line.startswith(prefix):
                return line
        return ""

    def test_happywan_lock_brief_says_happywan_not_minimax(self):
        brief = self.locks.lock_brief(_locks(HAPPYWAN))
        self.assertIn("HappyWan", brief)
        self.assertNotIn("MiniMax", brief)
        for token in VENDOR_TOKENS:
            self.assertNotIn(token, brief, "锁说明里还留着厂商名 %r" % token)
        self.assertEqual(
            self._line(HAPPYWAN, "出镜路线："),
            "出镜路线：HappyWan 45秒（单段最长 45 秒；本片 45 秒 → 1 段）")

    def test_wan3_lock_brief_projects_the_pack(self):
        brief = self.locks.lock_brief(_locks(WAN3))
        self.assertIn("出镜路线：Wan 3.0 30秒（单段最长 30 秒；本片 30 秒 → 1 段）", brief)
        for token in VENDOR_TOKENS:
            self.assertNotIn(token, brief, "锁说明里还留着厂商名 %r" % token)

    def test_unit_count_follows_the_pack_not_a_constant(self):
        ninety = _locks(WAN3)
        ninety["duration_seconds"] = 90
        self.assertEqual(self._line(ninety, "出镜路线："),
                         "出镜路线：Wan 3.0 30秒（单段最长 30 秒；本片 90 秒 → 3 段）")
        line = self._line(SEEDANCE, "出镜路线：")
        self.assertIn("单段最长 15 秒", line, "收窄档被包的并集上界冒充了：%s" % line)
        self.assertIn("本片 60 秒 → 4 段", line)

    def test_unknown_pack_says_unselected_not_a_vendor(self):
        for source in (
            {"model": "", "duration_seconds": 45},
            {"route": "", "model": "", "track": "1"},
            {"model": "", "route": "route-does-not-exist", "duration_seconds": 45},
        ):
            with self.subTest(source=source):
                line = self._line(source, "出镜路线：")
                self.assertEqual(line, "出镜路线：未选定")
                for token in VENDOR_TOKENS:
                    self.assertNotIn(token, line)

    def test_seam_wording_does_not_contradict_the_route_line(self):
        ninety = _locks(WAN3)
        ninety["duration_seconds"] = 90
        brief = self.locks.lock_brief(ninety)
        self.assertIn("→ 3 段", brief)
        self.assertNotIn("段缝：单段", brief, "出镜锁说 3 段、段缝却说单段（自相矛盾）")
        self.assertIn("段缝：本片要分段", brief)
        chosen = _locks(WAN3)
        chosen["duration_seconds"] = 90
        chosen["seams"] = ["① 末帧定格承接", "② 换机位硬切"]
        self.assertEqual(self._line(chosen, "段缝："), "段缝：① 末帧定格承接、② 换机位硬切")
        self.assertEqual(self._line(WAN3, "段缝："), "段缝：单段", "一段装得下就还是单段")

    def test_internal_routing_key_stays_separate(self):
        """「模型：」是 parse_route 读的键，不是出镜说明；h3 / 空锁值不往正文写它。"""
        brief = self.locks.lock_brief(_locks(WAN3))
        self.assertNotIn("模型：h3", brief)
        self.assertIn("模型：h3", self._mount_header(WAN3))
        seedance = self.locks.lock_brief(_locks(SEEDANCE))
        self.assertIn("模型：2.0", seedance)
        for line in seedance.splitlines():
            if line.startswith("出镜路线："):
                self.assertTrue(line.startswith("出镜路线：Seedance 提示词（单段最长 15 秒"), line)

    def _mount_header(self, source):
        return importlib.import_module("end.stage_runner").mount_header("script", _locks(source), "", "")

    def test_full_p1_brief_has_no_legacy_vendor_label(self):
        """F3 的实证面：happywan 项目的 ``_内部_/路线.md`` 曾复述「MiniMax H3模型」。"""
        runner = importlib.import_module("end.stage_runner")
        seen = {}
        original = runner._write_model

        def fake(write_model, brief, pack, **kwargs):
            del write_model, pack, kwargs
            seen["brief"] = brief
            return {"text": ""}

        runner._write_model = fake
        try:
            runner._write_route({"brief": "x", "progress": {}}, tempfile.mkdtemp(),
                                _locks(HAPPYWAN), "", None)
            brief = seen["brief"]
            for token in VENDOR_TOKENS:
                self.assertNotIn(token, brief, "赛道分流简报里还有 %r" % token)
            self.assertIn("HappyWan", brief)
            self.assertIn("45 秒", brief)
        finally:
            runner._write_model = original


if __name__ == "__main__":
    unittest.main()
