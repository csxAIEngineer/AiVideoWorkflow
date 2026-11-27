"""AL-3: the A3 参考场景锁定模式 is one program-owned slot (locks.scene_lock_mode).

Reproduces the reviewed P1: the skeleton hardcoded 模式A, restore silently
rewrote a written 模式B to A, and dual-mode text could not be inferred.
"""

import json
import tempfile
import unittest
from pathlib import Path

from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


from Agents.workers.asset_skeleton import (
    asset_skeleton,
    asset_skeleton_failures,
    format_asset_skeleton,
    restore_asset_locks,
)
from end.repair_units import (
    MODE_OPTIONS,
    _infer_lock_mode_phrase,
    direction_labels,
)
from end.stage_runner import (
    _GRID_LOCK_A,
    _GRID_LOCK_B,
    _infer_grid_lock_line,
    _record_scene_lock_mode,
    _scene_lock_mode,
    patch_asset_phrases,
    stage_instruction,
)
from locks import (
    blank_locks,
    copy_locks,
    infer_scene_lock_mode,
    normalize_scene_lock_mode,
    read_locks,
    resolve_scene_lock_mode,
    write_locks,
)

SCRIPT = """## EP001-SC01｜内·卧室·日（0s - 15s）

出场：女主

▲ 女主坐在床边。
"""

MODE_A = "仅允许摄影机移动"
MODE_B = "允许按子区域切换机位"
MODE_B_SENTENCE = "允许按子区域切换机位与视角。"


def _grid_block(lock_line):
    return "\n".join((
        "#### 图3 · 卧室（九宫格）",
        "种类：九宫格",
        "格位：九宫格",
        "场景名称：卧室（资产图编号：图3）",
        "整板固定 16:9。",
        "全图共 9 格，不多不少。",
        lock_line,
        "格1：床边。",
        "格2：窗口。",
        "格3：书桌。",
        "格4：门口。",
        "格5：床尾。",
        "格6：衣柜。",
        "格7：台灯。",
        "格8：窗帘。",
        "格9：全景。",
        "格内编号 1~9，图外对照表。",
    ))


class SceneLockSlotTest(unittest.TestCase):
    def test_blank_and_copy_carry_the_slot(self):
        self.assertEqual(blank_locks()["scene_lock_mode"], "")
        self.assertEqual(copy_locks({"scene_lock_mode": "B"})["scene_lock_mode"], "B")
        self.assertEqual(copy_locks({})["scene_lock_mode"], "")

    def test_old_locks_json_without_the_slot_falls_back_to_inference(self):
        folder = Path(tempfile.mkdtemp())
        legacy = blank_locks()
        legacy.pop("scene_lock_mode")
        legacy["track"] = "1"
        (folder / "locks.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        locks = read_locks(folder)
        self.assertEqual(locks["scene_lock_mode"], "")
        self.assertEqual(locks["track"], "1")
        # Inference is the fallback, but it never contradicts a selected value.
        self.assertEqual(resolve_scene_lock_mode(locks, "模式B档"), "B")
        locks["scene_lock_mode"] = "A"
        self.assertEqual(resolve_scene_lock_mode(locks, "模式B档"), "A")

    def test_write_read_roundtrip_keeps_the_slot(self):
        folder = Path(tempfile.mkdtemp())
        locks = blank_locks()
        locks["scene_lock_mode"] = "B"
        write_locks(folder, locks)
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "B")

    def test_normalize_only_accepts_a_or_b(self):
        self.assertEqual(normalize_scene_lock_mode("A"), "A")
        self.assertEqual(normalize_scene_lock_mode("b"), "B")
        self.assertEqual(normalize_scene_lock_mode("模式A"), "")
        self.assertEqual(normalize_scene_lock_mode(None), "")
        self.assertEqual(normalize_scene_lock_mode(""), "")

    def test_inference_rules(self):
        self.assertEqual(infer_scene_lock_mode("【参考场景锁定模式】%s" % MODE_B), "B")
        self.assertEqual(infer_scene_lock_mode("模式A档"), "A")
        self.assertEqual(infer_scene_lock_mode("模式B，按子区域"), "B")
        self.assertEqual(infer_scene_lock_mode("模式A档或模式B档"), "")
        self.assertEqual(infer_scene_lock_mode("%s。%s。" % (MODE_A, MODE_B)), "")
        self.assertEqual(infer_scene_lock_mode(""), "")


class SkeletonReadsTheSlotTest(unittest.TestCase):
    def test_skeleton_formats_the_selected_mode_b(self):
        skeleton = asset_skeleton({"script": SCRIPT, "locks": {"scene_lock_mode": "B"}})
        self.assertEqual(skeleton["scene_lock_mode"], "B")
        text = format_asset_skeleton(skeleton)
        self.assertIn("【参考场景锁定模式】%s" % MODE_B_SENTENCE, text)
        self.assertNotIn(MODE_A, text)

    def test_unselected_slot_keeps_the_legacy_mode_a_default(self):
        text = format_asset_skeleton(asset_skeleton({"script": SCRIPT}))
        self.assertIn("【参考场景锁定模式】仅允许摄影机移动。", text)

    def test_restore_does_not_rewrite_a_written_mode_b_without_a_slot(self):
        skeleton = asset_skeleton({"script": SCRIPT})
        text = _grid_block("【参考场景锁定模式】%s" % MODE_B_SENTENCE)
        restored = restore_asset_locks(text, skeleton)
        self.assertIn(MODE_B_SENTENCE, restored)
        self.assertNotIn(MODE_A, restored)

    def test_restore_honors_the_selected_mode_b_over_a_written_mode_a(self):
        skeleton = asset_skeleton({"script": SCRIPT, "locks": {"scene_lock_mode": "B"}})
        text = _grid_block("【参考场景锁定模式】仅允许摄影机移动。")
        restored = restore_asset_locks(text, skeleton)
        self.assertIn("【参考场景锁定模式】%s" % MODE_B_SENTENCE, restored)
        self.assertNotIn(MODE_A, restored)
        self.assertIn("格1：床边。", restored)

    def test_restore_keeps_an_ambiguous_dual_mode_line_when_unselected(self):
        skeleton = asset_skeleton({"script": SCRIPT})
        text = _grid_block("【参考场景锁定模式】%s。%s。" % (MODE_A, MODE_B))
        restored = restore_asset_locks(text, skeleton)
        self.assertIn(MODE_A, restored)
        self.assertIn(MODE_B, restored)

    def test_restore_reset_of_an_ambiguous_block_still_gets_a_lock_line(self):
        skeleton = asset_skeleton({"script": SCRIPT})
        text = _grid_block("【参考场景锁定模式】%s。%s。" % (MODE_A, MODE_B))
        text = text.replace("场景名称：卧室（资产图编号：图3）", "场景名称：客厅（资产图编号：图9）")
        restored = restore_asset_locks(text, skeleton)
        self.assertIn("【参考场景锁定模式】", restored)
        self.assertIn("格1：【填写】", restored)
        self.assertNotIn("客厅", restored)

    def test_checker_validates_the_structured_slot_not_either_sentence(self):
        text = _grid_block("【参考场景锁定模式】%s" % MODE_B_SENTENCE)
        skeleton_b = asset_skeleton({"script": SCRIPT, "locks": {"scene_lock_mode": "B"}})
        errors = asset_skeleton_failures(text, skeleton_b)
        self.assertFalse(any("参考场景锁定模式" in item for item in errors), errors)
        skeleton_a = asset_skeleton({"script": SCRIPT, "locks": {"scene_lock_mode": "A"}})
        errors = asset_skeleton_failures(text, skeleton_a)
        self.assertTrue(any("应为模式A档" in item for item in errors), errors)

    def test_checker_stays_silent_on_mode_when_unselected(self):
        text = _grid_block("【参考场景锁定模式】%s" % MODE_B_SENTENCE)
        errors = asset_skeleton_failures(text, asset_skeleton({"script": SCRIPT}))
        self.assertFalse(any("参考场景锁定模式" in item for item in errors), errors)


class InferenceReadsTheSlotTest(unittest.TestCase):
    DUAL = "【九宫格内容分配】模式A档或模式B档原文"

    def test_grid_lock_line_uses_the_slot_when_both_modes_coexist(self):
        self.assertEqual(_infer_grid_lock_line(self.DUAL), "")
        self.assertEqual(_infer_grid_lock_line(self.DUAL, "B"), _GRID_LOCK_B)
        self.assertEqual(_infer_grid_lock_line(self.DUAL, "A"), _GRID_LOCK_A)

    def test_repair_phrase_uses_the_slot_when_both_modes_coexist(self):
        self.assertEqual(_infer_lock_mode_phrase(self.DUAL), "")
        self.assertEqual(_infer_lock_mode_phrase(self.DUAL, "B"), MODE_OPTIONS[1])
        self.assertEqual(_infer_lock_mode_phrase(self.DUAL, "A"), MODE_OPTIONS[0])
        # The selected phrase already present needs no insert.
        self.assertEqual(_infer_lock_mode_phrase(MODE_B_SENTENCE, "B"), "")

    def test_patch_asset_phrases_pastes_the_slot_sentence_on_dual_mode_text(self):
        raw = "\n".join((
            "#### 图3 · 卧室（九宫格）",
            "16:9",
            "【场景定位】卧室",
            "【九宫格内容分配】模式A档或模式B档",
            "【参考场景锁定模式】待选",
            "全图共 9 格",
            "格内编号 1~9，图外对照表",
        ))
        patched = patch_asset_phrases(
            raw, classify=lambda pieces: ["九宫格"], scene_lock_mode="B"
        )
        self.assertIn(MODE_B, patched)
        self.assertNotIn(MODE_A, patched)

    def test_direction_labels_offer_no_ab_menu_once_the_slot_is_selected(self):
        body = "\n".join((
            "#### 图3 · 卧室（九宫格）",
            "16:9",
            "【场景定位】卧室",
            "【九宫格内容分配】逐格",
            "【参考场景锁定模式】模式A档或模式B档",
            "全图共 9 格",
            "格内编号 1~9，图外对照表",
        ))
        labels = direction_labels(body, mode="B")
        self.assertNotIn(MODE_OPTIONS[0], labels)
        self.assertNotIn(MODE_OPTIONS[1], labels)
        self.assertIn("补上「%s」" % MODE_OPTIONS[1], labels)
        # Without a slot the historical two-choice menu stays.
        menu = direction_labels(body)
        self.assertIn(MODE_OPTIONS[0], menu)
        self.assertIn(MODE_OPTIONS[1], menu)

    def test_stage_instruction_locks_the_selected_mode(self):
        instr = stage_instruction("asset", {"scene_lock_mode": "B"})
        self.assertIn("已锁定为模式B档", instr)
        self.assertIn(MODE_B_SENTENCE, instr)
        self.assertNotIn(MODE_A, instr)
        # Unselected: the historical A/B guidance stays (test_a3_lock_prompt).
        open_instr = stage_instruction("asset")
        self.assertIn(MODE_A, open_instr)
        self.assertIn(MODE_B, open_instr)


class RecordSceneLockModeTest(unittest.TestCase):
    def test_user_choice_b_persists_to_locks_json(self):
        folder = Path(tempfile.mkdtemp())
        write_locks(folder, blank_locks())
        locks = read_locks(folder)
        choices = {"图-0": {"model": False, "phrase": MODE_OPTIONS[1]}}
        updated = _record_scene_lock_mode(folder, locks, "", choices)
        self.assertEqual(updated["scene_lock_mode"], "B")
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "B")
        self.assertEqual(_scene_lock_mode(folder, {}), "B")

    def test_inference_never_contradicts_a_selected_mode(self):
        folder = Path(tempfile.mkdtemp())
        locks = blank_locks()
        locks["scene_lock_mode"] = "B"
        write_locks(folder, locks)
        updated = _record_scene_lock_mode(folder, read_locks(folder), "模式A档", {})
        self.assertEqual(updated["scene_lock_mode"], "B")
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "B")

    def test_unambiguous_inference_writes_the_empty_slot(self):
        folder = Path(tempfile.mkdtemp())
        write_locks(folder, blank_locks())
        updated = _record_scene_lock_mode(
            folder, read_locks(folder), "【参考场景锁定模式】模式B，按子区域", {}
        )
        self.assertEqual(updated["scene_lock_mode"], "B")
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "B")

    def test_ambiguous_text_leaves_the_slot_empty(self):
        folder = Path(tempfile.mkdtemp())
        write_locks(folder, blank_locks())
        updated = _record_scene_lock_mode(folder, read_locks(folder), "模式A档或模式B档", {})
        self.assertEqual(updated["scene_lock_mode"], "")
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "")

    def test_explicit_user_choice_may_change_a_selected_mode(self):
        folder = Path(tempfile.mkdtemp())
        locks = blank_locks()
        locks["scene_lock_mode"] = "A"
        write_locks(folder, locks)
        choices = {"图-0": {"model": False, "phrase": MODE_OPTIONS[1]}}
        updated = _record_scene_lock_mode(folder, read_locks(folder), "", choices)
        self.assertEqual(updated["scene_lock_mode"], "B")
        self.assertEqual(read_locks(folder)["scene_lock_mode"], "B")


if __name__ == "__main__":
    unittest.main()
