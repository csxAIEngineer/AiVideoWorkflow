# -*- coding: utf-8 -*-
"""Case 5685c555d477 §9.5 / §10.2-3 same-family duration misread regressions.

Three adjudicated fixes (lead, 2026-12-16):
  1. Compound 「N分M秒」/「N分钟M秒」 reads N*60+M at the total label, the 时长
     label and bare — 2分55秒 -> 175, not 120 (minutes only) or 55 (seconds only).
  2. An invalid clock third segment rejects the whole clock: 「总时长 2:55:99」
     -> None (ask), not the mm:ss prefix 175. Single-digit seconds 「2:5」 stays
     refused.
  3. parse_duration_answer accepts a bare clock answer 「2:55」->175 /
     「1:02:55」->3775; bare numbers unchanged; invalid clock -> None.

Anti-misread guards from the previous round must not regress: counts are not
durations (共4个), contiguous shot timelines take the last end, a lone 「N秒」
still reads, a bare 「时长 2:55」 without a total label is refused, and an aspect
ratio 9:16 is never a duration.

Run: python3 -m pytest tests/test_case_duration_family.py -q
"""
import unittest
from pathlib import Path

from end.locks import (
    blank_locks,
    explicit_duration_seconds,
    parse_duration_answer,
    prepare_locks,
)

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


class CompoundUnitTest(unittest.TestCase):
    """裁决1: N分M秒 = N*60+M at all three read sites."""

    def test_total_label_compound(self):
        self.assertEqual(explicit_duration_seconds("总时长 2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("总时长 2分钟55秒"), 175)
        self.assertEqual(explicit_duration_seconds("全长 2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("总计 1分5秒"), 65)
        self.assertEqual(explicit_duration_seconds("共 2分55秒"), 175)

    def test_duration_label_compound(self):
        self.assertEqual(explicit_duration_seconds("时长 2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("时长 2分钟55秒"), 175)
        self.assertEqual(explicit_duration_seconds("时长：2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("时长 2分 55秒"), 175)

    def test_bare_compound(self):
        self.assertEqual(explicit_duration_seconds("2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("2分钟55秒"), 175)

    def test_compound_zero_minutes_keeps_seconds(self):
        self.assertEqual(explicit_duration_seconds("总时长 0分30秒"), 30)

    def test_compound_total_wins_over_timeline(self):
        self.assertEqual(
            explicit_duration_seconds("总时长 2分55秒，镜头一（0-4秒）镜头二（4-8秒）"), 175
        )

    def test_minutes_only_total_unchanged(self):
        self.assertEqual(explicit_duration_seconds("总时长 2分钟"), 120)
        self.assertEqual(explicit_duration_seconds("时长 3分钟"), 180)

    def test_compound_answer(self):
        self.assertEqual(parse_duration_answer("2分55秒"), 175)


class InvalidClockRejectsWholeTest(unittest.TestCase):
    """裁决2: a malformed third segment refuses the entire clock."""

    def test_invalid_third_segment_is_not_prefix_read(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:55:99"))
        self.assertIsNone(explicit_duration_seconds("总时长 1:02:55:30"))

    def test_single_digit_seconds_still_refused(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:5"))

    def test_valid_clocks_still_read(self):
        self.assertEqual(explicit_duration_seconds("总时长 2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长 1:02:55"), 3775)
        self.assertEqual(explicit_duration_seconds("共 3:20"), 200)

    def test_invalid_clock_prepare_locks_asks_not_fills(self):
        locks = prepare_locks(_base_locks(), "总时长 2:55:99")
        self.assertIsNone(locks.get("duration_seconds"))

    def test_invalid_clock_answer_is_none(self):
        self.assertIsNone(parse_duration_answer("2:55:99"))
        self.assertIsNone(parse_duration_answer("2:5"))


class BareClockAnswerTest(unittest.TestCase):
    """裁决3: the duration question accepts a bare clock answer."""

    def test_mm_ss_answer(self):
        self.assertEqual(parse_duration_answer("2:55"), 175)

    def test_h_mm_ss_answer(self):
        self.assertEqual(parse_duration_answer("1:02:55"), 3775)

    def test_bare_number_answer_unchanged(self):
        self.assertEqual(parse_duration_answer("175"), 175)
        self.assertEqual(parse_duration_answer("45"), 45)

    def test_zero_clock_answer_is_none(self):
        self.assertIsNone(parse_duration_answer("0:00"))

    def test_bare_clock_in_brief_still_refused(self):
        # Only the answer parser accepts a bare clock; a brief without a total
        # label still falls back to the question (previous-round boundary).
        self.assertIsNone(explicit_duration_seconds("时长 2:55"))
        self.assertIsNone(explicit_duration_seconds("2:55"))


class PreviousRoundBoundariesTest(unittest.TestCase):
    """上一轮边界不回归（§9.5 留痕）。"""

    def test_verbatim_brief_locks_175(self):
        self.assertEqual(explicit_duration_seconds(CASE_BRIEF), 175)
        self.assertEqual(prepare_locks(_base_locks(), CASE_BRIEF)["duration_seconds"], 175)

    def test_unit_total(self):
        self.assertEqual(explicit_duration_seconds("总时长 45秒"), 45)

    def test_count_is_not_duration(self):
        self.assertIsNone(explicit_duration_seconds("共4个"))
        self.assertIsNone(explicit_duration_seconds("共4个角色"))
        self.assertEqual(explicit_duration_seconds("共4个角色，时长12秒"), 12)

    def test_timeline_takes_last_end(self):
        self.assertEqual(explicit_duration_seconds("0-4/4-8"), 8)
        self.assertEqual(explicit_duration_seconds("0-4秒/4-8秒"), 8)

    def test_lone_seconds_still_read(self):
        self.assertEqual(explicit_duration_seconds("30秒"), 30)

    def test_aspect_ratio_is_not_a_clock(self):
        self.assertIsNone(explicit_duration_seconds("画幅 9:16"))
        self.assertIsNone(explicit_duration_seconds("竖屏 9:16"))


if __name__ == "__main__":
    unittest.main()
