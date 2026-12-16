# -*- coding: utf-8 -*-
"""Case 5685c555d477 §9 regression: 「总时长 2:55」 (mm:ss) locked 2 seconds.

The explicit-total parser had no clock support, and the loose 「时长」 fallback
matched the substring 「时长 2」 inside 「总时长 2:55」, defaulting the unit to
seconds. These tests pin the verbatim brief at 175 seconds and guard the
anti-misread design (counts are not durations, shot timelines take the last
end, a lone 「N秒」 still reads).

Run: python3 -m pytest tests/test_case_duration_parse.py -q
"""
import unittest
from pathlib import Path

from end.locks import blank_locks, explicit_duration_seconds, prepare_locks

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE_BRIEF = (
    REPO_ROOT / "docs" / "reviews" / "case-5685c555d477-original-brief.txt"
).read_text(encoding="utf-8")


def _base_locks():
    locks = blank_locks()
    locks["track"] = "1"
    locks["source"] = "1"
    locks["model"] = "h3"
    locks["aspect"] = "9:16"
    return locks


class ClockTotalTest(unittest.TestCase):
    def test_verbatim_case_brief_locks_175_not_2(self):
        self.assertEqual(explicit_duration_seconds(CASE_BRIEF), 175)

    def test_mm_ss_total(self):
        self.assertEqual(explicit_duration_seconds("总时长 2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长：2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长 02:55"), 175)
        self.assertEqual(explicit_duration_seconds("全长 2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总计 2:55"), 175)

    def test_h_mm_ss_total(self):
        self.assertEqual(explicit_duration_seconds("总时长 1:02:55"), 3775)

    def test_clock_total_wins_over_shot_timeline(self):
        self.assertEqual(
            explicit_duration_seconds("总时长 2:55，镜头一（0-4秒）镜头二（4-8秒）"), 175
        )

    def test_invalid_clock_is_not_guessed(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:75"))
        self.assertIsNone(explicit_duration_seconds("总时长 0:00"))

    def test_aspect_ratio_is_not_a_clock_total(self):
        self.assertIsNone(explicit_duration_seconds("竖屏 9:16"))


class UnitTotalStillWorksTest(unittest.TestCase):
    def test_unit_total(self):
        self.assertEqual(explicit_duration_seconds("总时长 45秒"), 45)
        self.assertEqual(explicit_duration_seconds("总时长 2分钟"), 120)

    def test_labeled_duration(self):
        self.assertEqual(explicit_duration_seconds("时长 30秒"), 30)
        self.assertEqual(explicit_duration_seconds("时长：10秒"), 10)

    def test_unitless_label_without_colon_still_defaults_to_seconds(self):
        self.assertEqual(explicit_duration_seconds("时长 30"), 30)


class FallbackGuardsTest(unittest.TestCase):
    def test_count_words_are_not_durations(self):
        self.assertIsNone(explicit_duration_seconds("共4个"))
        self.assertIsNone(explicit_duration_seconds("共4个角色"))
        self.assertEqual(explicit_duration_seconds("共4个角色，时长12秒"), 12)

    def test_bare_clock_under_plain_label_is_refused_not_guessed(self):
        # 「时长 2:55」 without a total label: refuse the unit-less read of the
        # minutes part; ask the user instead of locking 2 seconds.
        self.assertIsNone(explicit_duration_seconds("时长 2:55"))
        self.assertIsNone(explicit_duration_seconds("时长：2:55"))

    def test_timeline_takes_the_last_end(self):
        self.assertEqual(explicit_duration_seconds("0-4秒/4-8秒"), 8)
        self.assertEqual(explicit_duration_seconds("镜头一（0-4秒）镜头二（4-8秒）"), 8)

    def test_lone_seconds_still_read(self):
        self.assertEqual(explicit_duration_seconds("30秒"), 30)
        self.assertEqual(explicit_duration_seconds("15秒玄幻仙侠打斗对决"), 15)

    def test_mm_ss_act_ranges_are_not_shot_spans(self):
        self.assertIsNone(explicit_duration_seconds("时间：00:00-00:25\n时间：00:25-00:50"))


class PrepareLocksTest(unittest.TestCase):
    def test_prepare_locks_fills_175_from_the_case_brief(self):
        locks = prepare_locks(_base_locks(), CASE_BRIEF)
        self.assertEqual(locks["duration_seconds"], 175)

    def test_prepare_locks_keeps_an_existing_duration_lock(self):
        base = _base_locks()
        base["duration_seconds"] = 45
        locks = prepare_locks(base, CASE_BRIEF)
        self.assertEqual(locks["duration_seconds"], 45)


if __name__ == "__main__":
    unittest.main()
