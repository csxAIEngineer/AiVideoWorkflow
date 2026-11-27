"""AL-2: skeleton shrink deletes dropped blocks (with an archive), no dead loop.

Reproduces the reviewed P1: keep_missing resurrected old 图N, repair had no
delete item, 「自增图号：图N 不在骨架里」 burned REPAIR_LIMIT and the asset gate
only offered ASSET_REVISE forever.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


from end.repair_units import apply_repairs, skeleton_repair_units, units_for
from end.stage_runner import execute, keep_missing_asset_blocks

# 无场次标题：骨架只锁角色图，测试聚焦图块增删本身。
V1 = """# 第001集｜皮肤卫士

出场：女主、小怪兽、旧角色

▲ 女主坐在床边。
"""
V2_SHRINK = """# 第001集｜皮肤卫士

出场：女主、小怪兽

▲ 女主坐在床边。
"""
V2_GROW = """# 第001集｜皮肤卫士

出场：女主、小怪兽、新角色

▲ 女主坐在床边。
"""


def _role_block(number, title):
    return "\n".join((
        "#### 图%d · %s（角色）" % (number, title),
        "种类：角色",
        "格位：四格",
        "16:9",
        "全图共 4 格",
        "五官 10 项锁定",
        "声纹",
        "≤8 词音色速览标签",
        "fifth panel",
        "different face",
        "格1：正面。",
        "格2：侧面。",
        "格3：背面。",
        "格4：特写。",
    ))


def _locks():
    return {
        "track": "1",
        "source": "1",
        "model": "h3",
        "aspect": "16:9",
        "duration_seconds": 15,
        "material_mode": "M1",
    }


def _project(pipeline):
    return {
        "template": "short-drama-director",
        "model": "qwen3.8-flash",
        "brief": "女主手臂很痒。",
        "progress": {"pipeline": dict(pipeline)},
    }


def _folder(script, assets):
    folder = Path(tempfile.mkdtemp())
    internal = folder / "_内部_"
    internal.mkdir()
    (internal / "剧本.md").write_text(script + "\n", encoding="utf-8")
    (internal / "assets.md").write_text(assets, encoding="utf-8")
    return folder


class KeepMissingSkeletonTest(unittest.TestCase):
    def test_without_a_skeleton_the_old_keep_behavior_is_unchanged(self):
        previous = "#### 图1 · 甲\nA\n\n#### 图2 · 乙\nB\n"
        merged = keep_missing_asset_blocks(previous, "#### 图1 · 甲\n新\n")
        self.assertIn("图2 · 乙", merged)
        self.assertIn("新", merged)

    def test_skeleton_shrink_drops_the_removed_subjects_blocks(self):
        skeleton = {"assets": [{"id": "图1"}, {"id": "图2"}]}
        previous = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"), _role_block(3, "旧角色"))) + "\n"
        fresh = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"))) + "\n"
        merged = keep_missing_asset_blocks(previous, fresh, skeleton=skeleton)
        self.assertIn("图1 · 女主", merged)
        self.assertIn("图2 · 小怪兽", merged)
        self.assertNotIn("图3", merged)
        self.assertNotIn("旧角色", merged)

    def test_skeleton_shrink_drops_old_blocks_even_when_the_new_draft_omits_them_too(self):
        skeleton = {"assets": [{"id": "图1"}]}
        previous = "#### 图1 · 甲\nA\n\n#### 图9 · 自造\nB\n"
        merged = keep_missing_asset_blocks(previous, "", skeleton=skeleton)
        self.assertIn("图1 · 甲", merged)
        self.assertNotIn("图9", merged)

    def test_invented_new_blocks_outside_the_skeleton_are_not_kept(self):
        skeleton = {"assets": [{"id": "图1"}]}
        previous = "#### 图1 · 甲\nA\n"
        fresh = "#### 图1 · 甲\n新\n\n#### 图9 · 自造\nB\n"
        merged = keep_missing_asset_blocks(previous, fresh, skeleton=skeleton)
        self.assertIn("新", merged)
        self.assertNotIn("图9", merged)

    def test_empty_skeleton_never_deletes(self):
        previous = "#### 图1 · 甲\nA\n\n#### 图2 · 乙\nB\n"
        merged = keep_missing_asset_blocks(previous, "#### 图1 · 甲\n新\n", skeleton={"assets": []})
        self.assertIn("图2 · 乙", merged)
        merged = keep_missing_asset_blocks(previous, "#### 图1 · 甲\n新\n", skeleton=None)
        self.assertIn("图2 · 乙", merged)


class SkeletonRepairUnitsTest(unittest.TestCase):
    def test_missing_locked_figure_gets_an_executable_append_unit(self):
        skeleton = {
            "assets": [
                {"id": "图1", "title": "女主", "kind": "角色", "grid": "四格", "slots": ["格1", "格2", "格3", "格4"]},
                {"id": "图2", "title": "新角色", "kind": "角色", "grid": "四格", "slots": ["格1", "格2", "格3", "格4"]},
            ],
            "scene_lock_mode": "",
        }
        text = _role_block(1, "女主") + "\n"
        units = skeleton_repair_units(skeleton, text)
        self.assertEqual([unit["id"] for unit in units], ["图-add-2"])
        self.assertEqual(units[0]["number"], 2)
        self.assertNotIn("index", units[0])
        self.assertIn("#### 图2 · 新角色（角色）", units[0]["body"])
        self.assertIn("格1：【填写】", units[0]["body"])
        self.assertIn("锁定图号缺失：图2", units[0]["suggestion"])

    def test_units_for_appends_skeleton_units_to_checker_units(self):
        skeleton = {
            "assets": [
                {"id": "图1", "title": "女主", "kind": "角色", "grid": "四格", "slots": ["格1"]},
                {"id": "图2", "title": "新角色", "kind": "角色", "grid": "四格", "slots": ["格1"]},
            ],
        }
        text = _role_block(1, "女主") + "\n"
        units = units_for("asset", "锁定图号缺失：图2", asset=text, skeleton=skeleton)
        self.assertEqual([unit["id"] for unit in units], ["图-add-2"])

    def test_append_unit_is_applied_as_a_new_block(self):
        skeleton = {
            "assets": [
                {"id": "图1", "title": "女主", "kind": "角色", "grid": "四格", "slots": ["格1"]},
                {"id": "图2", "title": "新角色", "kind": "角色", "grid": "四格", "slots": ["格1"]},
            ],
        }
        text = _role_block(1, "女主") + "\n"
        units = skeleton_repair_units(skeleton, text)
        applied = apply_repairs(
            "asset",
            units,
            [{"id": "图-add-2", "text": _role_block(2, "新角色")}],
            asset=text,
        )
        self.assertIn("#### 图1 · 女主", applied["image_prompts"])
        self.assertIn("#### 图2 · 新角色", applied["image_prompts"])
        self.assertNotIn("【填写】", applied["image_prompts"])

    def test_subject_replacement_gets_a_rewrite_unit_with_the_locked_skeleton(self):
        skeleton = {
            "assets": [
                {"id": "图1", "title": "女主", "kind": "角色", "grid": "四格", "slots": ["格1"]},
                {"id": "图2", "title": "新角色", "kind": "角色", "grid": "四格", "slots": ["格1"]},
            ],
        }
        text = "\n\n".join((_role_block(1, "女主"), _role_block(2, "旧角色"))) + "\n"
        units = skeleton_repair_units(skeleton, text)
        self.assertEqual([unit["id"] for unit in units], ["图-1"])
        self.assertEqual(units[0]["index"], 1)
        self.assertEqual(units[0]["number"], 2)
        self.assertIn("旧角色", units[0]["body"])
        self.assertIn("#### 图2 · 新角色（角色）", units[0]["suggestion"])
        self.assertIn("图号锁被改写", units[0]["suggestion"])

    def test_append_unit_without_a_reply_does_not_invent_a_block(self):
        skeleton = {
            "assets": [
                {"id": "图2", "title": "新角色", "kind": "角色", "grid": "四格", "slots": ["格1"]},
            ],
        }
        text = _role_block(1, "女主") + "\n"
        units = skeleton_repair_units(skeleton, text)
        applied = apply_repairs("asset", units, [], asset=text)
        self.assertNotIn("图2", applied["image_prompts"])


class AssetGateEscapeTest(unittest.TestCase):
    """The reviewed dead loop: script drops a subject, 自增图号 can never be fixed."""

    def _rewrite_pipeline(self, report):
        return {
            "current": "asset",
            "accepted": ["script"],
            "action": "rewrite",
            "passed": False,
            "only": "",
            "repair": report,
            "report": report,
            "repairs": 0,
        }

    def test_shrink_deletes_the_old_block_archives_it_and_passes_without_a_model_call(self):
        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"), _role_block(3, "旧角色"))) + "\n"
        folder = _folder(V2_SHRINK, assets)
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": assets}

        outcome = execute(
            _project(self._rewrite_pipeline("自增图号：图3 不在骨架里")),
            folder,
            _locks(),
            writer,
            lambda *a, **k: "pack",
        )
        self.assertEqual(calls, [])
        self.assertTrue(outcome["progress"]["pipeline"]["passed"], outcome["progress"]["pipeline"].get("report"))
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertIn("图1 · 女主", stored)
        self.assertIn("图2 · 小怪兽", stored)
        self.assertNotIn("图3", stored)
        self.assertNotIn("旧角色", stored)
        archives = list((folder / "history").glob("*-asset-skeleton-shrink"))
        self.assertEqual(len(archives), 1)
        archived = (archives[0] / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertIn("图3 · 旧角色", archived)
        manifest = json.loads((archives[0] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["reason"], "asset-skeleton-shrink")

    def test_failed_archive_forbids_the_deletion(self):
        from end.history_keep import ArchiveError

        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"), _role_block(3, "旧角色"))) + "\n"
        folder = _folder(V2_SHRINK, assets)

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            return {"image_prompts": assets}

        with patch("end.history_keep.archive_file", side_effect=ArchiveError("磁盘满了")):
            outcome = execute(
                _project(self._rewrite_pipeline("自增图号：图3 不在骨架里")),
                folder,
                _locks(),
                writer,
                lambda *a, **k: "pack",
            )
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertIn("图3 · 旧角色", stored)
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertFalse((folder / "history").exists() and list((folder / "history").glob("*")))

    def test_growth_writes_the_missing_locked_block_through_a_repair_unit(self):
        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"))) + "\n"
        folder = _folder(V2_GROW, assets)
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"repairs": [{"id": "图-add-3", "text": _role_block(3, "新角色")}]}

        outcome = execute(
            _project(self._rewrite_pipeline("锁定图号缺失：图3")),
            folder,
            _locks(),
            writer,
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1)
        self.assertIn("#### 图3 · 新角色（角色）", calls[0])
        self.assertIn("格1：【填写】", calls[0])
        self.assertTrue(outcome["progress"]["pipeline"]["passed"], outcome["progress"]["pipeline"].get("report"))
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertIn("#### 图3 · 新角色（角色）", stored)
        self.assertNotIn("【填写】", stored)

    def test_subject_replacement_at_the_same_number_rewrites_and_archives(self):
        # 剧本删了旧角色、加了新角色：图3 锁给新角色，旧图3 正文不能复活。
        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"), _role_block(3, "旧角色"))) + "\n"
        folder = _folder(V2_GROW, assets)
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"repairs": [{"id": "图-2", "text": _role_block(3, "新角色")}]}

        outcome = execute(
            _project(self._rewrite_pipeline("图号锁被改写：图3 应是 新角色")),
            folder,
            _locks(),
            writer,
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1)
        self.assertIn("#### 图3 · 新角色（角色）", calls[0])
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertNotIn("旧角色", stored)
        self.assertIn("#### 图3 · 新角色（角色）", stored)
        archives = list((folder / "history").glob("*-asset-skeleton-shrink"))
        self.assertEqual(len(archives), 1)
        self.assertIn("旧角色", (archives[0] / "_内部_" / "assets.md").read_text(encoding="utf-8"))
        self.assertTrue(outcome["progress"]["pipeline"]["passed"], outcome["progress"]["pipeline"].get("report"))


if __name__ == "__main__":
    unittest.main()
