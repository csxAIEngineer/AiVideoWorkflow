"""Regression: pure-scene / VO promo stuck at the asset machine check.

Case: server project 2f666ecb4f77「丝路新通」(2026-12-01). A character-less
landscape promo wrote ``出场：无`` in every scene. The asset skeleton extractor
only reads 出场/道具 name lines, so the skeleton came back empty and
``asset_skeleton_failures`` fail-closed with 「剧本缺出场，不能生成资产骨架」,
while the writer model could only emit a scene-only board (forbidden by the
contract). Auto-repair looped 3x and the project dead-locked at the asset gate.

Minimal fix that unblocked the live project: register the prose subjects as
props via ``道具：`` lines (cast non-empty, kind=道具).

Root-cause fix (A', branch fix/asset-cast-root-cause): a genuinely character-less
scenery/VO promo (no character cast AND no character dialogue) is now a supported
type whose skeleton is scene cards; the cast fail-closed check only fires for an
accidental character drop. These tests pin both the fix and the retained
protection, plus the heuristic gaps found along the way:

* ``_PROP_MARK`` only recognises medical/product words, so a ``（道具）`` suffix
  inside an 出场 line is NOT classified as a prop (it becomes a 角色 card).
* the script-stage 「场次缺出场」 rule and the asset-stage fail-closed check do
  not fire at the same point, so an empty cast slips through to the asset gate.

    python3 -m unittest tests.test_asset_skeleton_no_cast
"""

import unittest
from pathlib import Path

from Agents.workers.asset_skeleton import (
    asset_skeleton,
    asset_skeleton_failures,
    extract_asset_catalog,
    format_asset_skeleton,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "silvroad_2f666ecb4f77_no_cast.md"

# The same promo with the prose subjects registered as props (the minimal fix).
WITH_PROPS = """# 第001集｜丝路新通

- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜外·西北高空/驼队剪影·日（0s - 12s）

出场：无
道具：驼队剪影、金色光带

▲ 高空俯瞰金色光带过渡为驼队剪影。

## EP001-SC02｜外·祁连山麓/农田种子·日（12s - 24s）

出场：无
道具：玉米种子、雪水河流

▲ 雪水河流冲刷农田，玉米种子悬浮旋转。
"""


class CharacterlessSceneryTest(unittest.TestCase):
    """A' (root-cause fix): a genuinely character-less scenery/VO promo is a
    supported type; its skeleton is scene cards and the cast fail-closed check
    must not fire. Accidental character drops stay fatal."""

    def test_characterless_fixture_builds_scene_only_skeleton(self):
        script = FIXTURE.read_text(encoding="utf-8")
        self.assertIn("出场：无", script)
        skeleton = asset_skeleton({"script": script})
        self.assertTrue(skeleton["assets"])
        kinds = {item["kind"] for item in skeleton["assets"]}
        self.assertTrue(kinds <= {"场景母版", "九宫格"}, kinds)
        errors = asset_skeleton_failures("", skeleton)
        self.assertFalse(any("剧本缺出场" in e for e in errors), errors)

    def test_contract_no_longer_bans_scene_only_board_for_characterless(self):
        skeleton = asset_skeleton({"script": FIXTURE.read_text(encoding="utf-8")})
        contract = format_asset_skeleton(skeleton)
        self.assertNotIn("不要按场次地点另建一份只有场景的资产板", contract)
        self.assertIn("锁定槽", contract)

    def test_accidental_character_drop_still_fails_closed(self):
        # No 出场 names but a character speaks -> not an intentional scenery film.
        script = (
            "# 第001集｜丢角色\n\n## EP001-SC01｜内·卧室·日（0s - 15s）\n\n"
            "出场：无\n\n▲ 女主坐在床边。\n\n女主：好痒……根本停不下来！\n"
        )
        skeleton = asset_skeleton({"script": script})
        self.assertEqual(skeleton["assets"], [])
        errors = asset_skeleton_failures("#### 图1 · 卧室\n场景名称：卧室\n", skeleton)
        self.assertTrue(any("剧本缺出场" in e for e in errors), errors)


class PropLinesUnlockTest(unittest.TestCase):
    def test_prop_lines_make_cast_non_empty_and_drop_the_fail_closed_error(self):
        skeleton = asset_skeleton({"script": WITH_PROPS})
        self.assertTrue(skeleton["assets"])
        kinds = {item["kind"] for item in skeleton["assets"]}
        self.assertIn("道具", kinds)
        errors = asset_skeleton_failures("", skeleton)
        self.assertFalse(any("剧本缺出场" in e for e in errors), errors)

    def test_prop_line_names_are_props_not_characters(self):
        catalog = extract_asset_catalog(WITH_PROPS)
        props = [item for item in catalog if item["kind"] == "道具"]
        titles = " ".join(item["title"] for item in props)
        self.assertIn("驼队剪影", titles)
        self.assertIn("玉米种子", titles)


class PropMarkHeuristicGapTest(unittest.TestCase):
    def test_prop_suffix_inside_cast_line_is_not_recognised_as_prop(self):
        # Documents the gap: （道具） in an 出场 line does not match _PROP_MARK
        # (medical/product words only), so the subject becomes a 角色 card and
        # the writer's prop body then trips 「主体种类与锁定不一致」.
        script = WITH_PROPS.replace("道具：驼队剪影、金色光带", "出场：驼队剪影（道具）、金色光带（道具）")
        script = script.replace("出场：无\n出场：", "出场：")
        catalog = extract_asset_catalog(script)
        matched = [item for item in catalog if "驼队剪影" in item["title"]]
        self.assertTrue(matched)
        self.assertEqual(matched[0]["kind"], "角色")


if __name__ == "__main__":
    unittest.main()
