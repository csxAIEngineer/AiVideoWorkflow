"""Case 4a9655ea0716: the opening VO must not be read twice (重复旁白).

Golden spec is the unedited landed-spec snapshot in
``tests/fixtures/case-4a9655ea0716/spec.json`` (14 storyboard rows, 3 feed
units, greedy grouping yields 5 groups). Diagnosis:
``docs/case-4a9655ea0716-重复旁白诊断.md``. Two text-layer defects combined:

1. The board hung the same opening VO on S01 and S02
   (``shots[0].narration == shots[1].narration``).
2. ``_shot_slices`` returned three empty slices (5 greedy groups != 3 units),
   and ``_unit_spoken_fields``'s ``has_data=False`` fallback borrowed the
   neighbouring template row's narration: unit 2 received the VO,
   ``delivery_prompt`` appended it, and the vendor read it a second time.

Pre-fix observation (2026-12-16, .venv-test, recorded here as the contrast):

    groups: [[15,15],[15,11],[11,11],[11,5,5],[4,4,4,4,4]]   # 5 组
    slices: [[], [], []]
    unit 1 narration= '竟宁元年，汉以宫女王嫱赐匈奴呼韩邪单于为阏氏。'
    unit 2 narration= '竟宁元年，汉以宫女王嫱赐匈奴呼韩邪单于为阏氏。'  # 借自 shots[1]
    unit 3 narration= '无'
    delivery_prompt(unit 2) appended:
      画外旁白，人物不要对口型，嘴保持自然闭合：[Chinese] 竟宁元年……

Post-fix (pinned below): unplaceable units speak "" (dialogue AND narration)
with a WARNING, the unit-2 submit prompt carries no VO, and the board dedup
keeps an exactly repeated narration on its first row only. The normal
aggregation path (covered rows with data) is pinned unchanged.

    .venv-test/bin/python -m pytest tests/test_narration_double_read.py -o addopts="-p no:cacheprovider" -q
"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import Agents.workers.storyboard_skeleton as skeleton_module
import end.seam_ledger as seam_ledger
import end.workflow_from_spec as workflow_from_spec
from Agents.workers.storyboard_skeleton import (
    restore_storyboard_locks,
    storyboard_skeleton,
    storyboard_skeleton_failures,
)
from end.render.prompts import delivery_prompt
from end.seam_ledger import _board_rows, _shot_slices
from end.stage_runner import group_shot_durations
from end.storyboard_contract import _blocks
from end.workflow_from_spec import _unit_spoken_fields, assemble_steps

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "case-4a9655ea0716"
SPEC = json.loads((FIX / "spec.json").read_text(encoding="utf-8"))
VO = "竟宁元年，汉以宫女王嫱赐匈奴呼韩邪单于为阏氏。"
NEAR_VO = "竟宁二年，汉以宫女王嫱赐匈奴呼韩邪单于为阏氏。"  # 相近句：只差一个字
LOCKS = {"model": "happywan-45"}  # 生产路线：45/33/41s 三单元


def _narration_fields(text):
    return {
        block["id"]: (block.get("fields") or {}).get("旁白")
        for block in _blocks(text)
    }


def _board(narration_1, narration_2):
    return (
        "## S01\n动作：甲\n时长：15\n对白：无\n旁白：%s\n\n"
        "## S02\n动作：乙\n时长：15\n对白：无\n旁白：%s\n"
        % (narration_1, narration_2)
    )


def _flat_skeleton(narration_1="", narration_2=""):
    return {"shots": [
        {"id": "S01", "duration": 15, "dialogue": "", "narration": narration_1},
        {"id": "S02", "duration": 15, "dialogue": "", "narration": narration_2},
    ]}


class ShotSlicesMismatchTest(unittest.TestCase):
    def test_greedy_grouping_yields_five_groups_not_three(self):
        durations = [float(shot["duration"]) for shot in SPEC["shots"]]
        self.assertEqual(durations, [15, 15, 15, 11, 11, 11, 11, 5, 5, 4, 4, 4, 4, 4])
        self.assertEqual(group_shot_durations(durations), [
            [15.0, 15.0], [15.0, 11.0], [11.0, 11.0],
            [11.0, 5.0, 5.0], [4.0, 4.0, 4.0, 4.0, 4.0],
        ])

    def test_mismatch_returns_three_empty_slices_with_warning(self):
        rows = _board_rows(SPEC)
        self.assertEqual(len(rows), 14)
        with self.assertLogs("end.seam_ledger", level="WARNING") as captured:
            slices = _shot_slices(rows, 3)
        self.assertEqual(slices, [[], [], []])
        self.assertTrue(any("失配" in line for line in captured.output))

    def test_one_to_one_fallback_still_wins_and_stays_silent(self):
        # 3 rows / 3 units but greedy groups are 2: the 1:1 fallback is kept
        # unchanged and must not log the mismatch warning.
        rows = [
            {"id": "S01", "duration": 15},
            {"id": "S02", "duration": 15},
            {"id": "S03", "duration": 15},
        ]
        with patch.object(seam_ledger._LOG, "warning") as warned:
            slices = _shot_slices(rows, 3)
        self.assertEqual(slices, [[row] for row in rows])
        warned.assert_not_called()


class UnitSpokenFieldsTest(unittest.TestCase):
    def setUp(self):
        self.by_id = {str(shot["id"]): shot for shot in SPEC["shots"]}

    def test_empty_covered_returns_empty_for_every_unit_with_warning(self):
        # Pre-fix: unit 2 returned shots[1]'s VO here (the neighbour borrow).
        for index in range(3):
            with self.assertLogs("end.workflow_from_spec", level="WARNING"):
                dialogue, narration = _unit_spoken_fields(
                    [], SPEC["shots"][index], self.by_id
                )
            self.assertEqual(dialogue, "", "unit %s" % (index + 1))
            self.assertEqual(narration, "", "unit %s" % (index + 1))
        self.assertNotIn(VO, narration)

    def test_covered_no_line_markers_are_data_not_the_fallback(self):
        # 「无」 markers set has_data=True: empty result via the normal join,
        # no fallback WARNING.
        covered = [{"id": "S03", "dialogue": "无", "narration": "无"}]
        with patch.object(workflow_from_spec._LOG, "warning") as warned:
            fields = _unit_spoken_fields(covered, SPEC["shots"][2], self.by_id)
        self.assertEqual(fields, ("", ""))
        warned.assert_not_called()

    def test_normal_aggregation_of_duplicate_rows_is_unchanged(self):
        # Covered rows with data aggregate exactly as before: the repeated VO
        # is kept once, bare 「无」 dialogue markers drop out.
        covered = [SPEC["shots"][0], SPEC["shots"][1]]
        with patch.object(workflow_from_spec._LOG, "warning") as warned:
            dialogue, narration = _unit_spoken_fields(
                covered, SPEC["shots"][0], self.by_id
            )
        self.assertEqual(dialogue, "")
        self.assertEqual(narration, VO)
        warned.assert_not_called()

    def test_normal_aggregation_joins_distinct_lines_in_shot_order(self):
        covered = [SPEC["shots"][4], SPEC["shots"][5]]  # S05, S06
        with patch.object(workflow_from_spec._LOG, "warning") as warned:
            dialogue, narration = _unit_spoken_fields(
                covered, SPEC["shots"][4], self.by_id
            )
        self.assertEqual(
            dialogue,
            "王昭君：……这是冻的。\n孩子母亲：我们自己有草药可以涂抹，就不劳阏氏费心了。",
        )
        self.assertEqual(narration, "")
        warned.assert_not_called()

    def test_manuscript_row_still_reads_the_stored_shot(self):
        # A row without spoken fields falls back to the stored shot by id —
        # the normal path's manuscript behaviour is untouched.
        with patch.object(workflow_from_spec._LOG, "warning") as warned:
            dialogue, narration = _unit_spoken_fields(
                [{"id": "S05"}], SPEC["shots"][4], self.by_id
            )
        self.assertEqual(dialogue, "王昭君：……这是冻的。")
        self.assertEqual(narration, "")
        warned.assert_not_called()


class AssembleChainTest(unittest.TestCase):
    def test_full_chain_unit2_narration_is_empty(self):
        with self.assertLogs("end.workflow_from_spec", level="WARNING"):
            _assets, shots, _sources = assemble_steps(SPEC, locks=LOCKS)
        self.assertEqual(len(shots), 3)
        self.assertEqual([shot["duration"] for shot in shots], [45, 33, 41])
        for shot in shots:
            self.assertEqual(shot["dialogue"], "", shot["id"])
            self.assertEqual(shot["narration"], "", shot["id"])
        self.assertNotIn(VO, shots[1]["narration"])
        # The packed manuscript itself is untouched: unit 2's own 台词栏 facts
        # (「无台词」＋两句对白) still ride in its prompt.
        self.assertIn("无台词", shots[1]["prompt"])
        self.assertIn("这是冻的", shots[1]["prompt"])
        self.assertNotIn(VO, shots[1]["prompt"])

    def test_delivery_prompt_no_longer_appends_the_vo_to_unit2(self):
        with self.assertLogs("end.workflow_from_spec", level="WARNING"):
            _assets, shots, _sources = assemble_steps(SPEC, locks=LOCKS)
        second = delivery_prompt(shots[1], [], 1, False, "reference", soundtrack="off")
        self.assertNotIn(VO, second)
        self.assertNotIn("画外旁白", second)
        # Unit 1 legitimately carries the VO inside its own manuscript 台词栏;
        # the fix must not strip that single intended reading.
        first = delivery_prompt(shots[0], [], 0, False, "reference", soundtrack="off")
        self.assertIn(VO, first)


class BoardNarrationDedupTest(unittest.TestCase):
    def _real_skeleton(self):
        return storyboard_skeleton({
            "source": SPEC.get("script") or "",
            "locks": {"model": "happywan-45", "duration_seconds": 119},
            "assets": SPEC.get("assets") or [],
        })

    def test_real_board_duplicate_merged_to_first_row(self):
        skeleton = self._real_skeleton()
        self.assertEqual(len(skeleton["shots"]), 14)
        with self.assertLogs("Agents.workers.storyboard_skeleton", level="WARNING"):
            restored = restore_storyboard_locks(SPEC["storyboard"], skeleton)
        self.assertEqual(restored.count(VO), 1)
        fields = _narration_fields(restored)
        self.assertEqual(fields["S01"], VO)
        self.assertEqual(fields["S02"], "无")
        # 非阻断：机检（镜号/时长/资产/对白锁）不因去重变红。
        self.assertEqual(storyboard_skeleton_failures(restored, skeleton), [])

    def test_near_identical_sentences_are_not_merged(self):
        with patch.object(skeleton_module._LOG, "warning") as warned:
            restored = restore_storyboard_locks(_board(VO, NEAR_VO), _flat_skeleton())
        fields = _narration_fields(restored)
        self.assertEqual(fields["S01"], VO)
        self.assertEqual(fields["S02"], NEAR_VO)
        warned.assert_not_called()

    def test_no_markers_and_unfilled_slots_do_not_participate(self):
        with patch.object(skeleton_module._LOG, "warning") as warned:
            restored = restore_storyboard_locks(_board("无", "【填写】"), _flat_skeleton())
        fields = _narration_fields(restored)
        self.assertEqual(fields["S01"], "无")
        self.assertEqual(fields["S02"], "【填写】")
        warned.assert_not_called()

    def test_skeleton_borne_duplicate_also_merges_to_first_row(self):
        # The repeat can come from the skeleton itself, not only the model
        # board: dedup compares the effective value after the lock overwrite.
        restored = restore_storyboard_locks(
            _board("无", "无"), _flat_skeleton(VO, VO)
        )
        fields = _narration_fields(restored)
        self.assertEqual(fields["S01"], VO)
        self.assertEqual(fields["S02"], "无")
        self.assertEqual(restored.count(VO), 1)


if __name__ == "__main__":
    unittest.main()
