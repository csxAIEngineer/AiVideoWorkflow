# -*- coding: utf-8 -*-
"""Drill intent capture regressions (fix/drill-intent-capture, plan A).

Case 6818c4c0fd61: a 0-4/4-8/8-11/11-15s timeline locked 4 seconds because the
bare 「N秒」 match took the first span's end, and prepare_locks then skipped
the duration question forever.
Case 291f97174d48: a bright-lighting brief got the 温子仁 extremely-low-light
card because the genre route never reads lighting constraints.
"""
import unittest

from end.locks import (
    apply_selection,
    blank_locks,
    brief_style_constraints,
    explicit_duration_seconds,
    load_style_cards,
    pending_question,
    prepare_locks,
    style_look_conflict,
    style_question,
)

LUMORA_BRIEF = (
    "🎬 镜头一（0-4秒）：深夜宿舍，情绪具象化\n"
    "🎬 镜头二（4-8秒）：一句话输入，奇迹发生\n"
    "🎬 镜头三（8-11秒）：风格百变，专业赋能\n"
    "🎬 镜头四（11-15秒）：品牌落版，定格记忆\n"
    "赛博朋克风格的彩色霓虹光芒，纯黑背景。画幅：9:16"
)
CAT_BRIEF = (
    "竖屏9:16，真人写实恐怖短片，时长30秒。场景为明亮清晰的现代公寓客厅，"
    "光线充足以规避AI暗部噪点与形变风险。"
)


def _base_locks():
    locks = blank_locks()
    locks["track"] = "1"
    locks["source"] = "1"
    locks["model"] = "h3"
    locks["aspect"] = "9:16"
    return locks


class DurationExtractionTest(unittest.TestCase):
    def test_contiguous_shot_timeline_is_the_total(self):
        self.assertEqual(explicit_duration_seconds(LUMORA_BRIEF), 15)

    def test_lone_span_is_a_single_segment(self):
        self.assertEqual(explicit_duration_seconds("镜头1（0-4秒）：深夜宿舍"), 4)

    def test_labels_still_win(self):
        self.assertEqual(explicit_duration_seconds("时长30秒"), 30)
        self.assertEqual(explicit_duration_seconds("时长：10秒"), 10)
        self.assertEqual(explicit_duration_seconds("总时长15秒，镜头一（0-4秒）镜头二（4-8秒）"), 15)

    def test_count_words_are_not_durations(self):
        self.assertEqual(explicit_duration_seconds("共4个角色，时长12秒"), 12)
        self.assertIsNone(explicit_duration_seconds("共4个角色"))

    def test_non_contiguous_spans_do_not_sum(self):
        self.assertIsNone(explicit_duration_seconds("镜头1（0-4秒） 镜头2（8-11秒）"))

    def test_bare_seconds_outside_spans_still_read(self):
        self.assertEqual(explicit_duration_seconds("15秒玄幻仙侠打斗对决，有法术特效"), 15)
        self.assertEqual(explicit_duration_seconds("30秒"), 30)

    def test_prepare_locks_no_longer_silently_locks_the_first_span_end(self):
        locks = prepare_locks(_base_locks(), LUMORA_BRIEF)
        self.assertEqual(locks["duration_seconds"], 15)
        self.assertEqual(locks["seams"], [])
        self.assertEqual(pending_question(locks)["id"], "style")

    def test_fast_path_duration_text_follows_the_timeline(self):
        from end.gate_policy import _brief_duration_text

        self.assertEqual(_brief_duration_text(LUMORA_BRIEF), "15秒")
        self.assertEqual(_brief_duration_text(CAT_BRIEF), "30秒")
        self.assertEqual(_brief_duration_text("雨夜"), "30秒")


class StyleConstraintTest(unittest.TestCase):
    def test_constraints_read_lighting_and_medium(self):
        self.assertEqual(brief_style_constraints(CAT_BRIEF)["lighting"], "bright")
        self.assertEqual(brief_style_constraints(LUMORA_BRIEF)["medium"], "neon")
        self.assertEqual(brief_style_constraints("都市情感，无打斗"), {"lighting": "", "medium": ""})

    def test_conflict_rules(self):
        self.assertTrue(style_look_conflict("极低照度·幽闭·冷绿·局部强光", {"lighting": "bright"}))
        self.assertTrue(style_look_conflict("手绘水彩背景·柔和日光", {"medium": "neon"}))
        self.assertFalse(style_look_conflict("中轴对称·高对比·冷蓝深红", {"lighting": "bright"}))
        self.assertFalse(style_look_conflict("极低照度·幽闭·冷绿", {}))

    def test_bright_horror_brief_does_not_recommend_the_low_light_card(self):
        cards = load_style_cards(CAT_BRIEF)
        marked = [card for card in cards if card.get("recommended")]
        self.assertEqual(len(marked), 1)
        self.assertNotEqual(marked[0]["title"], "温子仁")
        self.assertNotIn("极低照度", marked[0]["look"])

    def test_named_studio_in_brief_outranks_genre_route(self):
        cards = load_style_cards("恐怖短片，想要吉卜力（工作室）的感觉，明亮清晰")
        marked = [card for card in cards if card.get("recommended")]
        self.assertEqual(len(marked), 1)
        self.assertIn("吉卜力", marked[0]["title"])

    def test_unconstrained_brief_keeps_genre_recommendation(self):
        cards = load_style_cards("都市情感，无打斗")
        marked = [card for card in cards if card.get("recommended")]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["title"], "王家卫")


class StyleConflictConfirmTest(unittest.TestCase):
    def _question(self, brief):
        return style_question(load_style_cards(brief))

    def test_conflicting_explicit_pick_is_refused_with_a_confirm_path(self):
        question = self._question(CAT_BRIEF)
        locks = prepare_locks(_base_locks(), CAT_BRIEF)
        updated, error = apply_selection(locks, question, "温子仁", cards=question["cards"], brief=CAT_BRIEF)
        self.assertIn("确认覆盖", error)
        self.assertEqual(updated["style_look"], "")

    def test_explicit_confirm_prefix_overrides(self):
        question = self._question(CAT_BRIEF)
        locks = prepare_locks(_base_locks(), CAT_BRIEF)
        updated, error = apply_selection(
            locks, question, "确认覆盖：温子仁", cards=question["cards"], brief=CAT_BRIEF
        )
        self.assertEqual(error, "")
        self.assertEqual(updated["style_source"], "温子仁")

    def test_recommend_path_is_compliant_without_confirm(self):
        question = self._question(CAT_BRIEF)
        locks = prepare_locks(_base_locks(), CAT_BRIEF)
        updated, error = apply_selection(locks, question, "按你的推荐走", cards=question["cards"], brief=CAT_BRIEF)
        self.assertEqual(error, "")
        self.assertNotEqual(updated["style_source"], "温子仁")

    def test_neon_brief_refuses_the_watercolor_card(self):
        question = self._question(LUMORA_BRIEF)
        title = next(card["title"] for card in question["cards"] if "吉卜力" in card["title"])
        locks = prepare_locks(_base_locks(), LUMORA_BRIEF)
        updated, error = apply_selection(locks, question, title, cards=question["cards"], brief=LUMORA_BRIEF)
        self.assertIn("确认覆盖", error)
        updated, error = apply_selection(
            locks, question, "确认覆盖：" + title, cards=question["cards"], brief=LUMORA_BRIEF
        )
        self.assertEqual(error, "")
        self.assertEqual(updated["style_source"], title)

    def test_without_brief_the_old_behaviour_is_unchanged(self):
        question = self._question(CAT_BRIEF)
        locks = prepare_locks(_base_locks(), CAT_BRIEF)
        updated, error = apply_selection(locks, question, "温子仁", cards=question["cards"])
        self.assertEqual(error, "")
        self.assertEqual(updated["style_source"], "温子仁")


if __name__ == "__main__":
    unittest.main()
