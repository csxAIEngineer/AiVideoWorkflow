# -*- coding: utf-8 -*-
"""Case 5685c555d477 §9.5 follow-up #5: rare malformed duration inputs.

Lead adjudications (2026-12-16, 案例后续 #5):
  1. Mixed-unit compound 「2分55s」 (seconds written 「s」, not 「秒」) reads
     175 at all three read sites: the _TOTAL_LABEL compound branch, the 时长
     label seconds tail, and the bare compound. 总时长 2分55s / 时长 2分55s /
     bare 2分55s all -> 175.
  2. A clock with a malformed tail rejects the whole value -> None: the
     negative lookahead tightens from (?![:：]\\d) to (?![\\d:：]), so an
     overlong seconds prefix (「2:5599」), a lone trailing colon (「2:55:」),
     an invalid third segment (「2:55:99」) and a non-digit third segment
     (「2:55:aa」) all fall back to the question instead of a prefix read.
     parse_duration_answer's clock fullmatch already rejects these outright.
  3. Valid clocks do not regress: 2:55 -> 175, 1:02:55 -> 3775, 共 3:20 -> 200,
     总时长 0:30 -> 30; the h:mm:ss third segment is consumed before the
     lookahead runs, so it never misfires on a legal clock.
  4. Every previous guard stays: the (?<!总) lookbehind, the colon guard,
     counts are not durations (共4个), contiguous timelines take the last end
     (0-4/4-8 -> 8), a lone 「N秒」, 总时长 2分钟 -> 120, the verbatim brief
     -> 175, bare 「时长 2:55」 -> None, aspect 9:16 -> None, and
     parse_duration_answer("2:55") -> 175.

Run: python3 -m pytest tests/test_case_malformed_duration.py -q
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


class MixedUnitCompoundTest(unittest.TestCase):
    """裁决1: 「N分Ms」 (seconds unit s) = N*60+M at all three read sites."""

    def test_total_label_mixed_seconds(self):
        self.assertEqual(explicit_duration_seconds("总时长 2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("全长 2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("总计 2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("共 2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("总时长2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("总时长：2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("总时长 2分钟55s"), 175)

    def test_duration_label_mixed_seconds(self):
        self.assertEqual(explicit_duration_seconds("时长 2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("时长：2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("时长 2分钟55s"), 175)
        self.assertEqual(explicit_duration_seconds("时长 2分 55s"), 175)

    def test_bare_mixed_seconds(self):
        self.assertEqual(explicit_duration_seconds("2分55s"), 175)
        self.assertEqual(explicit_duration_seconds("2分钟55s"), 175)

    def test_mixed_seconds_answer(self):
        self.assertEqual(parse_duration_answer("2分55s"), 175)
        self.assertEqual(parse_duration_answer("总时长 2分55s"), 175)
        self.assertEqual(parse_duration_answer("时长 2分55s"), 175)

    def test_mixed_seconds_prepare_locks(self):
        self.assertEqual(
            prepare_locks(_base_locks(), "总时长 2分55s")["duration_seconds"], 175
        )
        self.assertEqual(
            prepare_locks(_base_locks(), "2分55s")["duration_seconds"], 175
        )

    def test_plain_seconds_compound_unchanged(self):
        # The 秒 spelling must keep working at every site (no regression).
        self.assertEqual(explicit_duration_seconds("总时长 2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("时长 2分55秒"), 175)
        self.assertEqual(explicit_duration_seconds("2分55秒"), 175)

    def test_decimal_minutes_compound(self):
        # 「1.5分30秒」->120 was already normal; the s spelling matches it.
        self.assertEqual(explicit_duration_seconds("1.5分30秒"), 120)
        self.assertEqual(explicit_duration_seconds("1.5分30s"), 120)
        self.assertEqual(explicit_duration_seconds("总时长 1.5分30s"), 120)

    def test_leftmost_duration_still_wins(self):
        # Multiple durations: leftmost wins (existing convention, not a bug).
        self.assertEqual(explicit_duration_seconds("90秒 2分55秒"), 90)
        self.assertEqual(explicit_duration_seconds("90秒 2分55s"), 90)


class MalformedClockTailTest(unittest.TestCase):
    """裁决2: a malformed clock tail rejects the whole value -> None."""

    def test_overlong_seconds_prefix_rejected(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:5599"))
        self.assertIsNone(explicit_duration_seconds("总时长 2:551"))
        self.assertIsNone(explicit_duration_seconds("共 2:5599"))

    def test_lone_trailing_colon_rejected(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:55:"))
        self.assertIsNone(explicit_duration_seconds("总时长 2:55："))

    def test_invalid_third_segment_rejected(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:55:99"))

    def test_non_digit_third_segment_rejected(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:55:aa"))

    def test_malformed_clock_prepare_locks_asks_not_fills(self):
        for text in ("总时长 2:5599", "总时长 2:55:", "总时长 2:55:99", "总时长 2:55:aa"):
            locks = prepare_locks(_base_locks(), text)
            self.assertIsNone(locks.get("duration_seconds"), text)

    def test_malformed_clock_answer_fullmatch_consistent(self):
        # parse_duration_answer's clock fullmatch rejects the same shapes.
        self.assertIsNone(parse_duration_answer("2:5599"))
        self.assertIsNone(parse_duration_answer("2:55:"))
        self.assertIsNone(parse_duration_answer("2:55:99"))
        self.assertIsNone(parse_duration_answer("2:55:aa"))
        self.assertIsNone(parse_duration_answer("总时长 2:5599"))


class ValidClockNoRegressionTest(unittest.TestCase):
    """裁决3: legal clocks keep reading; the lookahead never misfires."""

    def test_mm_ss_total(self):
        self.assertEqual(explicit_duration_seconds("总时长 2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总时长：2:55"), 175)

    def test_h_mm_ss_total_third_segment_consumed(self):
        self.assertEqual(explicit_duration_seconds("总时长 1:02:55"), 3775)
        self.assertEqual(explicit_duration_seconds("总时长 1:02:55，竖屏 9:16"), 3775)

    def test_other_total_labels(self):
        self.assertEqual(explicit_duration_seconds("共 3:20"), 200)
        self.assertEqual(explicit_duration_seconds("全长 2:55"), 175)
        self.assertEqual(explicit_duration_seconds("总计 0:30"), 30)

    def test_zero_minutes_clock(self):
        self.assertEqual(explicit_duration_seconds("总时长 0:30"), 30)

    def test_clock_followed_by_non_digit_text(self):
        self.assertEqual(explicit_duration_seconds("总时长 2:55。"), 175)
        self.assertEqual(explicit_duration_seconds("总时长 2:55 秒"), 175)

    def test_clock_answers(self):
        self.assertEqual(parse_duration_answer("2:55"), 175)
        self.assertEqual(parse_duration_answer("1:02:55"), 3775)
        self.assertEqual(parse_duration_answer("0:30"), 30)


class PreviousGuardsTest(unittest.TestCase):
    """裁决4: every existing guard stays (full counter-example list)."""

    def test_lookbehind_and_colon_guard(self):
        # 「时长 2:55」 without a total label: (?<!总) + colon guard refuse it.
        self.assertIsNone(explicit_duration_seconds("时长 2:55"))
        self.assertIsNone(explicit_duration_seconds("时长2:55"))

    def test_count_is_not_duration(self):
        self.assertIsNone(explicit_duration_seconds("共4个"))
        self.assertIsNone(explicit_duration_seconds("共4个角色"))
        self.assertEqual(explicit_duration_seconds("共4个角色，时长12秒"), 12)

    def test_timeline_takes_last_end(self):
        self.assertEqual(explicit_duration_seconds("0-4/4-8"), 8)
        self.assertEqual(explicit_duration_seconds("0-4秒/4-8秒"), 8)

    def test_lone_seconds_still_read(self):
        self.assertEqual(explicit_duration_seconds("30秒"), 30)
        self.assertEqual(explicit_duration_seconds("总时长 45秒"), 45)

    def test_minutes_only_total_unchanged(self):
        self.assertEqual(explicit_duration_seconds("总时长 2分钟"), 120)
        self.assertEqual(explicit_duration_seconds("时长 3分钟"), 180)

    def test_verbatim_brief_locks_175(self):
        self.assertEqual(explicit_duration_seconds(CASE_BRIEF), 175)
        self.assertEqual(prepare_locks(_base_locks(), CASE_BRIEF)["duration_seconds"], 175)

    def test_aspect_ratio_is_not_a_clock(self):
        self.assertIsNone(explicit_duration_seconds("画幅 9:16"))
        self.assertIsNone(explicit_duration_seconds("竖屏 9:16"))

    def test_single_digit_seconds_still_refused(self):
        self.assertIsNone(explicit_duration_seconds("总时长 2:5"))
        self.assertIsNone(parse_duration_answer("2:5"))

    def test_bare_clock_in_brief_still_refused(self):
        self.assertIsNone(explicit_duration_seconds("2:55"))

    def test_zero_clock_answer_is_none(self):
        self.assertIsNone(parse_duration_answer("0:00"))

    def test_bare_number_answer_unchanged(self):
        self.assertEqual(parse_duration_answer("175"), 175)
        self.assertEqual(parse_duration_answer("45"), 45)


if __name__ == "__main__":
    unittest.main()