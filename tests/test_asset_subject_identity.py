"""AL-1: asset locks and references bind to a subject (name + kind), not a 图 number.

Reproduces the reviewed P0: after the script drops 女主, 图1 locks 小怪兽 and the
old 女主 description / reference images must not silently pollute the new subject.
"""

import unittest

from Agents.workers.asset_skeleton import (
    asset_skeleton,
    asset_skeleton_failures,
    restore_asset_locks,
)
from end.stage_runner import assets_from_markdown

V1 = """## EP001-SC01｜内·卧室·日（0s - 15s）

出场：女主、小怪兽

▲ 女主坐在床边。
"""
V2 = """## EP001-SC01｜内·卧室·日（0s - 15s）

出场：小怪兽

▲ 小怪兽跳上床。
"""
V2_NEW = """## EP001-SC01｜内·卧室·日（0s - 15s）

出场：新角色、小怪兽

▲ 新角色进门。
"""
OLD_ASSETS = """#### 图1 · 女主（角色）
种类：角色
格位：四格
格1：年轻女性，长发，白色连衣裙。
格2：侧面。
格3：背面。
格4：特写。

#### 图2 · 小怪兽（角色）
种类：角色
格位：四格
格1：绿色小怪兽，圆眼。
格2：侧面。
格3：背面。
格4：特写。
"""


class RestoreSubjectIdentityTest(unittest.TestCase):
    def test_fill_follows_the_subject_when_figure_numbers_shift(self):
        skeleton = asset_skeleton({"script": V2})
        restored = restore_asset_locks(OLD_ASSETS, skeleton)
        self.assertIn("#### 图1 · 小怪兽（角色）", restored)
        self.assertIn("格1：绿色小怪兽，圆眼。", restored)
        self.assertNotIn("年轻女性，长发，白色连衣裙。", restored)
        self.assertNotIn("女主", restored)

    def test_genuinely_new_subject_gets_empty_slots_not_the_old_fill(self):
        skeleton = asset_skeleton({"script": V2_NEW})
        restored = restore_asset_locks(OLD_ASSETS, skeleton)
        block1 = restored.split("#### 图2")[0]
        self.assertIn("#### 图1 · 新角色（角色）", block1)
        self.assertIn("格1：【填写】", block1)
        self.assertNotIn("年轻女性", block1)
        self.assertIn("格1：绿色小怪兽，圆眼。", restored)
        errors = asset_skeleton_failures(restored, skeleton)
        self.assertTrue(any("填写" in item for item in errors), errors)

    def test_same_subject_keeps_fill_even_without_kind_suffix(self):
        skeleton = asset_skeleton({"script": V1})
        text = "#### 图1 · 女主\n格1：年轻女性，长发，白色连衣裙。\n"
        restored = restore_asset_locks(text, skeleton)
        self.assertIn("格1：年轻女性，长发，白色连衣裙。", restored)

    def test_kind_conflict_is_reported_and_fill_dropped(self):
        skeleton = asset_skeleton({"script": V1})
        text = "#### 图1 · 女主（道具）\n格1：年轻女性，长发，白色连衣裙。\n"
        errors = asset_skeleton_failures(text, skeleton)
        self.assertTrue(any("主体种类与锁定不一致" in item for item in errors), errors)
        restored = restore_asset_locks(text, skeleton)
        self.assertNotIn("年轻女性", restored)


class ReferencesSubjectIdentityTest(unittest.TestCase):
    def test_references_do_not_follow_a_changed_subject_at_the_same_id(self):
        previous = [
            {"id": "图1", "title": "女主（角色）", "subject_kind": "character", "references": ["U1"]},
        ]
        items = assets_from_markdown("#### 图1 · 小怪兽（角色）\n格1：绿色小怪兽。\n", previous)
        self.assertEqual(items[0]["references"], [])
        self.assertEqual(items[0]["subject"], "小怪兽（角色）")

    def test_references_travel_with_a_moved_subject(self):
        previous = [
            {"id": "图1", "title": "女主（角色）", "subject_kind": "character", "references": ["U1"]},
            {"id": "图2", "title": "小怪兽（角色）", "subject_kind": "character", "references": ["U2"], "depends_on": "图1"},
        ]
        items = assets_from_markdown("#### 图1 · 小怪兽（角色）\n格1：绿色小怪兽。\n", previous)
        self.assertEqual(items[0]["references"], ["U2"])
        self.assertEqual(items[0]["depends_on"], "图1")

    def test_decorative_rename_keeps_references(self):
        previous = [{"id": "图1", "title": "胶囊道具", "subject_kind": "prop", "references": ["U1"]}]
        items = assets_from_markdown("#### 图1 · 胶囊道具设定图\n甲\n", previous)
        self.assertEqual(items[0]["references"], ["U1"])

    def test_scene_master_and_grid_do_not_swap_references(self):
        previous = [
            {"id": "图1", "title": "卧室（母版）", "subject_kind": "location", "references": ["U1"]},
            {"id": "图2", "title": "卧室（九宫格）", "subject_kind": "location", "references": ["U2"]},
        ]
        text = "#### 图1 · 卧室（九宫格）\n格1：床边。\n\n#### 图2 · 卧室（母版）\n整板：卧室全景。\n"
        items = assets_from_markdown(text, previous)
        self.assertEqual(items[0]["references"], ["U2"])
        self.assertEqual(items[1]["references"], ["U1"])


if __name__ == "__main__":
    unittest.main()
