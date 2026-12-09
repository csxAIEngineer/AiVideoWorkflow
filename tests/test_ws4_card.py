# -*- coding: utf-8 -*-
"""WS-4（P2.5 第一步）：路线事实进提示词。

钉三件事：
  1. **能力卡注入**——P1 剧本 / P3 分镜 / P4 封装的阶段指令末尾挂一节 ``【本路线能力】``，
     数字随锁值（路线包）变，正文里没有模型名。
  2. **槽位渲染器**——``registry.suite_original`` 读原文后按 ``resolve_slots`` 替换 ``{{slot}}``；
     替换后仍有 ``{{`` / ``}}`` 残留 → **抛**（不许把占位符发给模型）。
  3. **``packing_plan_note`` 不再对模型撒谎**——凑满/最长的秒数来自路线，2.0 档说 15。

纯本地：不联网、不打模型。
"""

import importlib
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _registry():
    from AI.skills import registry
    return registry


def _pr():
    import pack_resolver
    return pack_resolver


class CapabilityCardTest(unittest.TestCase):
    """落点：三个 stage 各一处，锚点稳定可快照。"""

    @classmethod
    def setUpClass(cls):
        cls.sr = importlib.import_module("end.stage_runner")

    def _text(self, stage, locks):
        return str(self.sr.stage_instruction(stage, locks) or "")

    def test_anchor_present_on_p1_p3_p4(self):
        for stage in ("script", "storyboard", "feed"):
            text = self._text(stage, {"model": "h3", "duration_seconds": 60})
            self.assertIn(self.sr.CAPABILITY_ANCHOR, text, "%s 的阶段指令没挂能力卡" % stage)
            head, _, rest = text.partition(self.sr.CAPABILITY_ANCHOR)
            self.assertTrue(head.endswith("\n\n"), "%s 的卡不是独立小节（前面没空行）" % stage)
            lines = rest.strip("\n").splitlines()
            self.assertTrue(lines and all(line.startswith("- ") for line in lines),
                            "%s 的卡正文形状不对：%r" % (stage, lines[:2]))

    def test_card_absent_on_other_stages(self):
        for stage in ("asset", "seam", "recon"):
            self.assertNotIn(self.sr.CAPABILITY_ANCHOR, self._text(stage, {"model": "h3"}),
                             "%s 不该在本批挂卡（裁决权还没交）" % stage)

    def test_numbers_follow_the_route(self):
        cases = (
            ({"model": "h3"}, "2–30 秒"),
            ({"model": "2.0"}, "2–30 秒"),                     # 包口径：seedance 一包两档
            ({"model": "2.5"}, "2–30 秒"),
            ({"route": {"pack": "happywan-45"}}, "2–45 秒"),
            ({"route": {"pack": "minih3-15"}}, "4–15 秒"),
        )
        for locks, want in cases:
            text = self._text("feed", dict(locks))
            self.assertIn(want, text, "%s 的卡里没写 %s：%s" % (locks, want, text[-400:]))

    def test_total_seconds_enters_the_card(self):
        # 旧行为：总时长只在 locks 里，模型看不到「本片要几段」。
        brief = self._text("script", {"model": "h3", "duration_seconds": 90})
        self.assertIn("本片 90 秒 → 至少 3 段", brief)
        self.assertNotIn("本片", self._text("script", {"model": "h3"}))

    def test_card_has_no_model_name_token(self):
        for locks in ({"model": "h3"}, {"model": "2.0"}, {"route": {"pack": "happywan-45"}}):
            text = self._text("feed", dict(locks))
            card = text.split(self.sr.CAPABILITY_ANCHOR, 1)[1]
            for token in ("h3", "minimax", "wan3", "wan ", "seedance", "即梦", "万相", "Seedance"):
                self.assertNotIn(token, card.lower().replace("wan ", "wan-")
                                 if token.islower() else card,
                                 "卡里出现模型名 %r（耦合搬进正文了）" % token)

    def test_card_is_deterministic(self):
        locks = {"model": "2.0", "duration_seconds": 45}
        self.assertEqual(self._text("feed", locks), self._text("feed", dict(locks)))

    def test_feed_last_cut_number_follows_route(self):
        self.assertIn("最后一刀不超过 30 秒", self.sr.feed_last_cut_line({"model": "h3"}))
        self.assertIn("最后一刀不超过 15 秒", self.sr.feed_last_cut_line({"model": "2.0"}))
        # 裸 pack_limit() 恒 30 的那个缺陷：锁值不带 model 时仍应是默认档，不是 0 或空
        self.assertIn("最后一刀不超过 30 秒", self.sr.feed_last_cut_line())

    def test_seedance_sheet_points_at_the_card(self):
        text = self._text("feed", {"model": "2.5"})
        self.assertIn("本路线能力", text)
        self.assertIn(self.sr.CAPABILITY_ANCHOR, text)

    def test_variant_note_rescues_the_narrowed_lock(self):
        # seedance-prompts 的并集上界是 30，而 2.0 档 DP 按 15 分组：卡必须自己说清
        text = self._text("feed", {"model": "2.0", "duration_seconds": 60})
        self.assertIn("收窄到单段上限 15 秒", text)
        self.assertNotIn("收窄到单段上限", self._text("feed", {"model": "2.5", "duration_seconds": 60}))


class RoutePackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sr = importlib.import_module("end.stage_runner")

    def test_route_pack_precedence(self):
        self.assertEqual(self.sr.route_pack({"route": {"pack": "happywan-45"}, "model": "h3"}),
                         "happywan-45", "locks.route.pack 必须优先于 legacy 锁值")
        self.assertEqual(self.sr.route_pack({"model": "2.5"}), "seedance-prompts")
        self.assertEqual(self.sr.route_pack({}), "wan3-30", "空锁值落默认包（同 clip_limit 的兜底）")

    def test_effective_unit_max_never_looser_than_the_lock(self):
        sr = self.sr
        self.assertEqual(sr.effective_unit_max({"model": "2.0"}), 15)
        self.assertEqual(sr.effective_unit_max({"model": "h3"}), 30)
        self.assertEqual(sr.effective_unit_max({"route": {"pack": "minih3-15"}}), 15)


class SlotRendererTest(unittest.TestCase):
    """渲染器：槽换值 + 残留即抛。"""

    @classmethod
    def setUpClass(cls):
        cls.R = _registry()
        cls.pr = _pr()

    def test_known_slot_renders_per_route(self):
        route = {"pack": "happywan-45", "stage": "P4", "total_seconds": 60}
        out = self.R.render_md_slots("本路线单段上限 {{unit_max_seconds}} 秒", route=route, source="t")
        self.assertEqual(out, "本路线单段上限 45 秒")
        other = self.R.render_md_slots("本路线单段上限 {{unit_max_seconds}} 秒",
                                       route={"pack": "minih3-15", "stage": "P4"}, source="t")
        self.assertEqual(other, "本路线单段上限 15 秒")

    def test_text_without_slots_is_untouched(self):
        body = "一句话，没有槽位。"
        self.assertEqual(self.R.render_md_slots(body, route={"pack": "wan3-30"}), body)

    def test_unknown_slot_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.R.render_md_slots("上限 {{not_a_slot}} 秒", route={"pack": "wan3-30", "stage": "P4"})
        self.assertIn("not_a_slot", str(ctx.exception))

    def test_residual_braces_raise(self):
        # 花括号残留一律抛：正则吃不到的畸形形态也不许静默发给模型
        route = {"pack": "wan3-30", "stage": "P4"}
        for bad in ("残留 {{ 没写完", "半截 }} 收尾", "{{good}}{{{{oops}}}", "{{unit_max_seconds",
                    "{{ unit_max_seconds }} 与 {{ unknown_slot }}"):
            with self.assertRaises(RuntimeError, msg="没抛：%r" % bad):
                self.R.render_md_slots("上限 {{unit_max_seconds}}s " + bad, route=route)

    def test_base_pack_cannot_answer_route_slots(self):
        # base 没有 limits：槽无来源 → 抛（fail closed），不是悄悄发一个 30
        with self.assertRaises(RuntimeError):
            self.R.render_md_slots("上限 {{unit_max_seconds}} 秒", route={"pack": "base", "stage": "P4"})

    def test_suite_original_renders_and_caches_per_route(self):
        rel = "sd-feed-engine/SKILL.md"
        raw = self.R._read_original(self.R._suite_path(rel))
        self.assertNotIn("{{", raw)
        happy = self.R.suite_original(rel, route={"pack": "happywan-45", "stage": "P4"})
        mini = self.R.suite_original(rel, route={"pack": "minih3-15", "stage": "P4"})
        self.assertIn("≤50 张", happy)
        self.assertIn("≤9 张", mini)
        self.assertNotEqual(happy, mini, "同一份原文在两条路线上渲染出了同一份数字")

    def test_lint_sees_the_slots(self):
        # 槽名必须有来源（lint 的「占位符无来源 → 红」这条不能被我加的槽点亮）
        problems = [p for p in self.pr.lint() if "槽占位符" in p or "无来源" in p]
        self.assertEqual([], problems)


class StaleNumberTest(unittest.TestCase):
    """``stale_number`` 只许降：本轮把 124 条打到个位数，剩下的全是测试钉住的。"""

    def test_stale_number_is_zero(self):
        items = _pr().stale_number_items()
        self.assertEqual([], items, "stale_number 没清零（P3 准入门）：%s" % (items[:6],))
        # 唯一保留的写死秒数是厂商文档引用，必须走显式豁免并且出现在 hints 里
        marks = _pr().vendor_doc_lines()
        self.assertTrue(any("wan-adapter.md" in m["file"] for m in marks), marks)
        self.assertTrue([h for h in _pr().lint_hints() if "pack:vendor-doc" in h],
                        "豁免没进 lint_hints（口子不能悄悄生效）")

    def test_no_hardcoded_default_survives_in_mounted_originals(self):
        # 装配面扫描：带槽的行必须真的带槽（防止有人把数字又抄回正文）
        text = _pr().ref_text("sd-qc-engine/references/machine-check-manual.md") or ""
        hit = [line for line in text.splitlines()
               if line.startswith("| C1 |") and "模型上限（2.5" in line]
        self.assertEqual([], hit)


class PackingPlanNoteTest(unittest.TestCase):
    """第 3 件事：note 不再对任何锁值喊 30，而 DP 仍是执行者。"""

    @classmethod
    def setUpClass(cls):
        cls.plan = importlib.import_module("Agents.workers.feed.plan")

    def _state(self, locks, durations=(10, 8, 12, 9, 7, 10)):
        rows = []
        for index, seconds in enumerate(durations, 1):
            rows.append("## S%02d" % index)
            rows.append("时长：%s" % seconds)
        return {"storyboard": "\n".join(rows),
                "shots": [{"duration": seconds} for seconds in durations],
                "locks": dict(locks or {})}

    def _note(self, locks):
        return str(self.plan.packing_plan_note(self._state(locks)))

    def test_narrowed_lock_stops_lying_about_thirty(self):
        note = self._note({"model": "2.0"})
        self.assertIn("每段尽量凑满 15 秒", note)
        self.assertIn("单镜最长 15 秒", note)
        self.assertNotIn("凑满 30 秒", note)

    def test_default_route_still_says_thirty(self):
        note = self._note({"model": "h3"})
        self.assertIn("每段尽量凑满 30 秒", note)
        self.assertIn("单镜最长 30 秒", note)

    def test_min_units_from_route_facts(self):
        note = self._note({"route": {"pack": "minih3-15"}, "duration_seconds": 60})
        self.assertIn("本片 60s 至少要 4 段", note)

    def test_dp_still_decides(self):
        state = self._state({"model": "2.0"})
        groups = self.plan.packing_groups(state)
        note = self._note({"model": "2.0"})
        self.assertEqual(len(groups), note.count("【封装单元 "), "列出的单元不再来自 DP")
        for group in groups:
            self.assertLessEqual(sum(group), self.plan._packing_numbers(state)["unit_max"] * 2,
                                 "DP 分出来的段长与 note 宣称的上限毫无关系")

    def test_no_fabricated_number_when_route_is_unknown(self):
        # 没模型、没总时长：仍按默认路线给数（而不是留个 30 的空壳），且不崩
        note = self._note({})
        self.assertIn("每段尽量凑满 30 秒", note)


class RegistryPredicateTest(unittest.TestCase):
    """registry 里那两处「拿模型名当判据」必须回到包上。"""

    @classmethod
    def setUpClass(cls):
        cls.R = _registry()

    def test_source_no_longer_compares_model_names(self):
        import inspect
        src = inspect.getsource(self.R)
        self.assertNotIn('in {"h3", "wan", "wan3", "wan3.0"}', src)
        self.assertNotIn('.get("model") == "h3"', src)

    def test_shell_choice_and_contract_follow_the_pack(self):
        R = self.R
        for model, wan in (("h3", True), ("2.0", False), ("2.5", False), ("", True)):
            brief = "阶段：P4\n模型：%s" % model if model else "阶段：P4"
            shape = R.merge_prompt("feed", brief)
            self.assertEqual("万相官方公式" in shape or "按万相官方公式写" in shape, wan,
                             "壳文案的选择不再跟路线包一致：%s" % model)
            self.assertEqual("H3 四段英文字段" in shape, wan, "H3 契约的附加判据错了：%s" % model)

    def test_last_cut_number_is_pack_limit(self):
        R = _registry()
        self.assertIn("最后一刀不超过 30 秒", R.merge_prompt("feed", "模型：MiniMax H3"))
        self.assertIn("最后一刀不超过 15 秒", R.merge_prompt("feed", "模型：Seedance 2.0"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
