"""AR-07 batch 4: unit tests for the refill cluster moved to fold/refill.py.

Covers the pure functions directly (existing test_skeleton_fold.py exercises
them mostly through run_suite/run_generator), plus the facade discipline:
skeleton_fold re-exports every moved symbol, and internal calls inside moved
code keep resolving through the old skeleton_fold namespace so patch targets
stay valid.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from Agents.workers import skeleton_fold as sf
from Agents.workers.fold import refill

ROOT = Path(__file__).resolve().parents[1]

MOVED_SYMBOLS = [
    "_LABEL_LINE",
    "LEFTOVER_LABEL_NOTE",
    "unmatched_specialist_partials",
    "fold_has_empty_slots",
    "_STORY_CONTRACT_FIELDS",
    "_STORY_OPTIONAL_FILL",
    "_STORY_SLOT_LINE",
    "_REFILL_SYSTEM",
    "missing_contract_slots",
    "missing_slot_refill_system",
    "missing_slot_refill_prompt",
    "apply_missing_slot_refill",
    "_storyboard_field_map",
    "_storyboard_missing_slots",
    "_feed_missing_slots",
    "_expand_picture_layer_fills",
    "_stamp_storyboard_missing_slots",
    "leftover_merge_blocks",
    "apply_merge_to_empty_slots",
    "_folded_line_index",
    "_unused_note_text",
    "_draft_from_merge_raw",
    "_fill_empty_storyboard_slots",
]

STORYBOARD_FOLDED = "\n".join((
    "## S01",
    "动作：顾深低头整理领结。",
    "景别机位：近景",
    "时长：5",
    "",
    "## S02",
    "动作：【填写】",
    "景别机位：【填写】",
    "时长：5",
)) + "\n"

FEED_SKELETON = (
    "## 【封装单元 1/1】\n"
    "duration: 10\n"
    "总体描述:\n"
    "分镜:\n"
    "分镜1（00:00.000-00:10.000）：\n"
    "台词:\n"
    "负向清单:\n"
    "不要字幕、不要水印、不要复杂文字\n"
)


class FacadeTest(unittest.TestCase):
    def test_every_moved_symbol_is_reexported_identically(self):
        for name in MOVED_SYMBOLS:
            self.assertIs(getattr(sf, name), getattr(refill, name), name)

    def test_refill_imports_standalone_without_cycle(self):
        code = (
            "import Agents.workers.fold.refill as r;"
            "assert r.missing_slot_refill_system('feed');"
            "assert r.missing_contract_slots('asset', 'x') == []"
        )
        subprocess.check_output([sys.executable, "-c", code], cwd=str(ROOT))

    def test_patch_old_namespace_helper_reaches_moved_code(self):
        # Internal calls of moved code resolve through skeleton_fold at call time.
        with mock.patch.object(sf, "_note_as_markdown", return_value="替换正文。"):
            leftovers = sf.unmatched_specialist_partials(
                "storyboard", "动作：已盖。", [{"skill": "s", "text": "原始。"}],
            )
        self.assertEqual(leftovers, [{"skill": "s", "text": "替换正文。"}])

    def test_patch_feed_helper_reaches_fold_has_empty_slots(self):
        with mock.patch.object(sf, "_feed_has_empty_slots", return_value=True) as spy:
            self.assertTrue(sf.fold_has_empty_slots("任意正文", "feed"))
        self.assertTrue(spy.called)

    def test_patch_folded_merge_output_reaches_apply_refill(self):
        with mock.patch.object(sf, "folded_merge_output", return_value="PATCHED"):
            out = sf.apply_missing_slot_refill(
                "storyboard", STORYBOARD_FOLDED, "## S02\n动作：顾深站在门口。",
            )
        self.assertEqual(out, "PATCHED")

    def test_patch_reexport_visible_to_call_time_importers(self):
        # suite_graph/generator import these names inside functions at call time.
        with mock.patch.object(sf, "missing_contract_slots", return_value=[("U", "F")]):
            from Agents.workers.skeleton_fold import missing_contract_slots
            self.assertEqual(missing_contract_slots("feed", "x"), [("U", "F")])


class MissingContractSlotsTest(unittest.TestCase):
    def test_storyboard_lists_empty_action_and_camera_per_shot(self):
        self.assertEqual(
            sf.missing_contract_slots("storyboard", STORYBOARD_FOLDED),
            [("S02", "动作"), ("S02", "景别机位")],
        )

    def test_storyboard_picture_layer_expands_before_check(self):
        folded = "## S01\n画面层：近景，顾深低头整理领结。\n时长：5\n"
        self.assertEqual(sf.missing_contract_slots("storyboard", folded), [])

    def test_storyboard_optional_narration_only_when_present_but_empty(self):
        base = "## S01\n动作：顾深整理领结。\n景别机位：近景\n"
        self.assertEqual(sf.missing_contract_slots("storyboard", base), [])
        self.assertEqual(
            sf.missing_contract_slots("storyboard", base + "旁白：【填写】\n"),
            [("S01", "旁白")],
        )

    def test_feed_lists_empty_official_fields(self):
        missing = sf.missing_contract_slots("feed", FEED_SKELETON)
        self.assertIn(("单元1", "总体描述"), missing)
        self.assertIn(("单元1", "分镜"), missing)
        self.assertIn(("单元1", "台词"), missing)
        self.assertNotIn(("单元1", "负向清单"), missing)

    def test_other_tasks_have_no_contract_slots(self):
        self.assertEqual(sf.missing_contract_slots("asset", STORYBOARD_FOLDED), [])
        self.assertEqual(sf.missing_contract_slots("script", FEED_SKELETON), [])
        self.assertEqual(sf.missing_contract_slots("", ""), [])


class FoldHasEmptySlotsTest(unittest.TestCase):
    def test_fill_marker_always_counts_as_empty(self):
        self.assertTrue(sf.fold_has_empty_slots("动作：【填写】"))
        self.assertTrue(sf.fold_has_empty_slots("【填写任何说明】", "script"))

    def test_feed_units_detected_even_without_task(self):
        self.assertTrue(sf.fold_has_empty_slots(FEED_SKELETON))
        self.assertTrue(sf.fold_has_empty_slots(FEED_SKELETON, "feed"))

    def test_filled_feed_and_plain_text_are_not_empty(self):
        filled = FEED_SKELETON.replace(
            "总体描述:\n", "总体描述: 城市夜景。\n",
        ).replace(
            "分镜1（00:00.000-00:10.000）：\n",
            "分镜1（00:00.000-00:10.000）：镜头缓慢推近。\n",
        ).replace("台词:\n", "台词: 顾深：好。\n")
        self.assertFalse(sf.fold_has_empty_slots(filled, "feed"))
        self.assertFalse(sf.fold_has_empty_slots("一段普通正文。", "storyboard"))
        self.assertFalse(sf.fold_has_empty_slots(""))


class RefillPromptTest(unittest.TestCase):
    def test_system_prompt_is_constant_across_tasks(self):
        for task in ("", "feed", "storyboard", "asset"):
            self.assertEqual(sf.missing_slot_refill_system(task), refill._REFILL_SYSTEM)

    def test_prompt_lists_missing_pairs_and_consistency_rules(self):
        prompt = sf.missing_slot_refill_prompt(
            "storyboard", STORYBOARD_FOLDED, [("S02", "动作"), ("S02", "景别机位")],
        )
        self.assertIn("漏掉的槽：", prompt)
        self.assertIn("S02 动作", prompt)
        self.assertIn("S02 景别机位", prompt)
        self.assertIn("只返回漏掉的内容", prompt)
        self.assertIn("故事一致性", prompt)
        self.assertIn("已盖上的骨架：", prompt)
        self.assertNotIn("涉及多个单元", prompt)

    def test_multi_unit_hint_only_for_multiple_unit_labels(self):
        missing = [("单元1", "总体描述"), ("单元2", "总体描述")]
        prompt = sf.missing_slot_refill_prompt("feed", "", missing)
        self.assertIn("涉及多个单元", prompt)
        self.assertIn("【封装单元 N/M】", prompt)
        single = sf.missing_slot_refill_prompt("feed", "", [("单元1", "总体描述")])
        self.assertNotIn("涉及多个单元", single)
        shots = sf.missing_slot_refill_prompt(
            "storyboard", "", [("S01", "动作"), ("S02", "动作")],
        )
        self.assertNotIn("涉及多个单元", shots)

    def test_leftovers_render_with_skill_headings_and_skip_empty(self):
        prompt = sf.missing_slot_refill_prompt(
            "feed", "", [("单元1", "台词")],
            leftovers=[
                {"skill": "p45-previs", "text": "参考正文。"},
                {"skill": "empty", "text": "  "},
                "无技能正文。",
            ],
        )
        self.assertIn("可参考的专员正文（可能只是标签没对上）：", prompt)
        self.assertIn("## p45-previs", prompt)
        self.assertIn("参考正文。", prompt)
        self.assertIn("无技能正文。", prompt)
        self.assertNotIn("## empty", prompt)

    def test_empty_folded_omits_skeleton_section(self):
        prompt = sf.missing_slot_refill_prompt("feed", "  ", [])
        self.assertNotIn("已盖上的骨架：", prompt)


class LeftoverHelpersTest(unittest.TestCase):
    def test_folded_line_index_normalizes_label_colons(self):
        index = sf._folded_line_index("动作：顾深整理领结。\n\n景别机位: 近景\n")
        self.assertIn("动作：顾深整理领结。", index)
        self.assertIn("景别机位：近景", index)

    def test_unused_note_text_filters_stamped_lines_and_compresses_blanks(self):
        index = sf._folded_line_index("动作：顾深整理领结。")
        note = "动作: 顾深整理领结。\n额外正文。  \n\n\n另一行。"
        self.assertEqual(sf._unused_note_text(note, index), "额外正文。\n\n另一行。")

    def test_unmatched_specialist_partials_keeps_skill_and_unused_text(self):
        partials = [
            {"skill": "p45-previs", "text": "动作: 顾深整理领结。\n额外正文。"},
            {"skill": "fully-stamped", "text": "动作：顾深整理领结。"},
        ]
        self.assertEqual(
            sf.unmatched_specialist_partials("storyboard", "动作：顾深整理领结。", partials),
            [{"skill": "p45-previs", "text": "额外正文。"}],
        )
        self.assertEqual(sf.unmatched_specialist_partials("storyboard", "", None), [])

    def test_leftover_merge_blocks_maps_unmatched_bodies(self):
        text = sf.leftover_merge_blocks(
            "## S01\n动作：已盖。", [{"skill": "p45", "text": "没盖上的正文。"}],
        )
        self.assertIn("已经按对上的标签盖进骨架", text)
        self.assertIn("已盖上的骨架：", text)
        self.assertIn("## p45", text)
        self.assertIn("没盖上的正文。", text)
        bare = sf.leftover_merge_blocks("", [])
        self.assertNotIn("没盖上的专员正文（可能只是标签没对上）：", bare)
        self.assertNotIn("已盖上的骨架：", bare)


class DraftFromMergeRawTest(unittest.TestCase):
    def test_task_field_wins_then_fallback_keys(self):
        raw = json.dumps({"storyboard": "## S01", "text": "备用"}, ensure_ascii=False)
        self.assertEqual(sf._draft_from_merge_raw("storyboard", raw), "## S01")
        self.assertEqual(sf._draft_from_merge_raw("feed", raw), "## S01")
        self.assertEqual(
            sf._draft_from_merge_raw("feed", json.dumps({"text": "备用"})), "备用",
        )

    def test_non_json_and_empty_bodies(self):
        self.assertEqual(sf._draft_from_merge_raw("feed", "  单元1 总体描述：城市夜景。 "), "单元1 总体描述：城市夜景。")
        self.assertEqual(sf._draft_from_merge_raw("feed", ""), "")
        self.assertEqual(sf._draft_from_merge_raw("feed", '{"feed": 3}'), '{"feed": 3}')


class ApplyRefillTest(unittest.TestCase):
    def test_empty_folded_returns_raw_untouched(self):
        raw = '{"storyboard": "## S01"}'
        self.assertIs(sf.apply_missing_slot_refill("storyboard", "", raw), raw)

    def test_other_task_returns_folded(self):
        self.assertEqual(sf.apply_missing_slot_refill("script", STORYBOARD_FOLDED, "x"), STORYBOARD_FOLDED)

    def test_storyboard_stamps_only_missing_slots_and_keeps_locks(self):
        raw = json.dumps({"storyboard": "\n".join((
            "## S01",
            "动作：改写尝试。",
            "",
            "## S02",
            "动作：顾深站在民政局大厅门口。",
            "景别机位：中景",
        )) + "\n"}, ensure_ascii=False)
        out = json.loads(sf.apply_missing_slot_refill("storyboard", STORYBOARD_FOLDED, raw))["storyboard"]
        self.assertIn("动作：顾深低头整理领结。", out)
        self.assertNotIn("改写尝试。", out)
        s02 = out.split("## S02", 1)[1]
        self.assertIn("动作：顾深站在民政局大厅门口。", s02)
        self.assertIn("景别机位：中景", s02)
        self.assertIn("时长：5", out)

    def test_feed_unit_label_reply_stamps_into_skeleton(self):
        reply = "单元1 总体描述：城市夜景。"
        out = json.loads(sf.apply_missing_slot_refill("feed", FEED_SKELETON, reply))["feed"]
        # Wan renders the fill on the line following the official field header.
        self.assertIn("总体描述:\n城市夜景。", out)
        self.assertIn("## 【封装单元 1/1】", out)

    def test_feed_json_draft_refill_stays_intact_for_packing_plan(self):
        # When the extracted draft is itself a JSON body (not Wan-shaped), the
        # raw reply passes through untouched for apply_packing_plan.
        nested = json.dumps(
            {"feed": json.dumps({"总体描述": "城市夜景。"}, ensure_ascii=False)},
            ensure_ascii=False,
        )
        self.assertIs(sf.apply_missing_slot_refill("feed", FEED_SKELETON, nested), nested)


class ApplyMergeTest(unittest.TestCase):
    def test_empty_folded_returns_merge_raw(self):
        raw = '{"storyboard": "## S01"}'
        self.assertIs(sf.apply_merge_to_empty_slots("storyboard", "", raw), raw)

    def test_other_task_returns_merge_raw(self):
        self.assertEqual(sf.apply_merge_to_empty_slots("script", STORYBOARD_FOLDED, "汇总"), "汇总")

    def test_storyboard_merge_fills_only_empty_narration_slots(self):
        folded = "## S01\n动作：顾深低头整理领结。\n景别机位：近景\n旁白：【填写】\n声景：【填写】\n"
        merge = json.dumps({"storyboard": "## S01\n旁白：无\n声景：心跳。\n动作：改写。\n"}, ensure_ascii=False)
        out = json.loads(sf.apply_merge_to_empty_slots("storyboard", folded, merge))["storyboard"]
        self.assertIn("旁白：无", out)
        self.assertIn("声景：心跳。", out)
        self.assertIn("动作：顾深低头整理领结。", out)
        self.assertNotIn("改写。", out)

    def test_feed_informal_merge_stays_intact(self):
        raw = "一段没有单元标题的汇总正文。"
        self.assertIs(sf.apply_merge_to_empty_slots("feed", FEED_SKELETON, raw), raw)

    def test_feed_unit_merge_stamps_empty_fields(self):
        merge = "## 【封装单元 1/1】\n总体描述: 城市夜景。\n"
        out = json.loads(sf.apply_merge_to_empty_slots("feed", FEED_SKELETON, merge))["feed"]
        self.assertIn("城市夜景。", out)
        self.assertIn("不要字幕、不要水印、不要复杂文字", out)


if __name__ == "__main__":
    unittest.main()
