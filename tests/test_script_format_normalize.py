"""fix/seam-character-first: 剧本格式规范化，根治修补循环锚定坏格式。

真实 bug（本机 3b7b47dcc0f8）：模型写出嵌套加粗出场 / 加粗字段 / 尾部重复裸
``## SC0N`` 空头。修补提示词把上一稿喂回并要求「以它为底」，模型锚定坏格式，
机检永远不过。normalize_script_format 把坏格式规范化成 formal-script 标准，
restore_script_locks 先规范化再恢复锁/场头，落盘即干净草稿，断开锚定循环。
"""

import unittest
from pathlib import Path

from Agents.workers.script_skeleton import (
    normalize_script_format,
    parse_script_scenes,
    restore_script_locks,
    script_skeleton,
    script_skeleton_failures,
)

# 真实坏样本（data/web_projects/3b7b47dcc0f8/_内部_/剧本.md 的忠实副本）：
# 嵌套加粗出场、加粗画面/音效/台词/情绪、无对白说明、真实台词、尾部重复裸头。
BAD = """# EP001｜体态觉醒

## EP001-SC01｜外·草地·日（0s - 25s）
**出场：**
- **角色：** 棕发少女（棕色丸子头、淡紫色T恤，外貌特征严格一致）
- **道具：** 无

**画面：** 阳光明媚的户外草地，背景虚化。她身体前倾，双肩内扣，呈现圆肩驼背姿态。
**音效：** 沉闷的低频心跳声混合着微风拂过草地的沙沙声。
**台词：** （无对白，通过肢体语言展示错误体态）
**情绪：** 疲惫、沉重、压抑

## EP001-SC02｜外·草地·日（25s - 55s）
**出场：**
- **角色：** 棕发少女
- **道具：** 半透明骨骼线稿图层、彩色肌肉解剖图层（前锯肌绿色高亮、肩胛肌橙色高亮）

**画面：** 切换至半身特写。图层通过闪烁动画演示肌肉紧张机制。**严禁出现任何画面内文字标签。**
**音效：** 电子扫描音伴随轻微的电流滋滋声，配合高亮变化。
**台词：** （无解说性台词，完全依赖视觉特效传达“肌肉紧张”概念）
**情绪：** 专注、科普感、视觉冲击

## EP001-SC03｜外·草地·日（55s - 80s）
**出场：**
- **角色：** 棕发少女
- **道具：** 无

**画面：** 近景镜头。少女深吸一口气，挺胸抬头，下巴微扬。
**音效：** 清脆的风铃声结束全片，背景音乐转为轻快明亮的旋律。
**台词：** 挺直脊背，呼吸就顺了。看，世界都开阔了。
**情绪：** 自信、轻松、豁然开朗
## SC01｜外·草地·日（0s - 25s）

## SC02｜外·草地·日（25s - 55s）

## SC03｜外·草地·日（55s - 80s）
"""

STANDARD = """# 第001集｜工作标题

- EPISODE_ID：EP001
- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜内·地点·夜（0s - 15s）

出场：角色甲、角色乙

情绪：平静克制

▲ 可见动作。人物因阻力改变做法。

角色甲：具体台词。

【音效】必要的声音描述。

## 本集结束"""


def _locks():
    return {"duration_seconds": 80, "aspect": "16:9"}


class BadSampleNormalizeTest(unittest.TestCase):
    def setUp(self):
        self.norm = normalize_script_format(BAD)

    def test_cast_inline_contains_character_and_props(self):
        self.assertIn("出场：棕发少女", self.norm)
        self.assertIn("出场：棕发少女、半透明骨骼线稿图层、彩色肌肉解剖图层", self.norm)
        # 嵌套子列表与加粗出场头被合成 inline，不再残留
        self.assertNotIn("- **角色：**", self.norm)
        self.assertNotIn("**出场：**", self.norm)

    def test_no_markdown_bold_anywhere(self):
        self.assertNotIn("**", self.norm)
        self.assertNotIn("*", self.norm)

    def test_no_duplicate_bare_sc_heads(self):
        bare = [l for l in self.norm.splitlines() if l.strip().startswith("## SC")]
        self.assertEqual(bare, [])
        heads = [l.strip() for l in self.norm.splitlines() if l.strip().startswith("## EP001-SC")]
        self.assertEqual(len(heads), 3)
        self.assertEqual(len(set(heads)), 3)

    def test_field_mapping(self):
        self.assertIn("▲ 阳光明媚的户外草地", self.norm)
        self.assertIn("【音效】沉闷的低频心跳声", self.norm)
        self.assertIn("情绪：疲惫、沉重、压抑", self.norm)
        self.assertNotIn("**画面：**", self.norm)
        self.assertNotIn("**音效：**", self.norm)
        self.assertNotIn("**情绪：**", self.norm)
        # 画面内容里的加粗强调也被去掉
        self.assertIn("严禁出现任何画面内文字标签。", self.norm)

    def test_sc03_dialogue_attributed_to_character(self):
        self.assertIn("棕发少女：挺直脊背，呼吸就顺了。看，世界都开阔了。", self.norm)
        self.assertNotIn("**台词：**", self.norm)

    def test_no_dialogue_explanations_dropped(self):
        self.assertNotIn("无对白", self.norm)
        self.assertNotIn("无解说", self.norm)
        self.assertNotIn("通过肢体语言展示错误体态", self.norm)

    def test_title_and_scene_heading_text_preserved(self):
        self.assertIn("# EP001｜体态觉醒", self.norm)
        self.assertIn("## EP001-SC01｜外·草地·日（0s - 25s）", self.norm)
        self.assertIn("## EP001-SC03｜外·草地·日（55s - 80s）", self.norm)

    def test_idempotent(self):
        self.assertEqual(normalize_script_format(self.norm), self.norm)


class StandardPreservedTest(unittest.TestCase):
    def test_standard_format_preserved_verbatim(self):
        self.assertEqual(normalize_script_format(STANDARD), STANDARD)

    def test_standard_idempotent(self):
        once = normalize_script_format(STANDARD)
        self.assertEqual(normalize_script_format(once), once)

    def test_lock_lines_and_end_mark_preserved(self):
        norm = normalize_script_format(STANDARD)
        self.assertIn("- EPISODE_ID：EP001", norm)
        self.assertIn("- DURATION_TARGET：60 秒", norm)
        self.assertIn("- ASPECT_RATIO：16:9", norm)
        self.assertIn("## 本集结束", norm)


class MachineCheckClearedTest(unittest.TestCase):
    def test_cast_names_nonempty_after_normalize(self):
        norm = normalize_script_format(BAD)
        scenes = parse_script_scenes(norm)
        self.assertEqual([s["id"] for s in scenes], ["EP001-SC01", "EP001-SC02", "EP001-SC03"])
        for scene in scenes:
            self.assertTrue(scene.get("cast_names"), scene.get("id"))
        self.assertIn("棕发少女", scenes[0]["cast_names"])

    def test_skeleton_failures_cleared(self):
        norm = normalize_script_format(BAD)
        skeleton = script_skeleton({"locks": _locks(), "draft": norm})
        errors = script_skeleton_failures(norm, skeleton)
        self.assertFalse(any("缺出场" in e for e in errors), errors)
        self.assertFalse(any("标题不是锁定格式" in e for e in errors), errors)
        self.assertEqual(errors, [])

    def test_bad_sample_fails_before_normalize(self):
        skeleton = script_skeleton({"locks": _locks(), "draft": ""})
        errors = script_skeleton_failures(BAD, skeleton)
        self.assertTrue(any("缺出场" in e for e in errors), errors)
        self.assertTrue(any("标题不是锁定格式" in e for e in errors), errors)


class RestoreIntegrationTest(unittest.TestCase):
    def test_restore_does_not_reinsert_bare_heads_from_bad_prior(self):
        # 上一稿是坏格式 → skeleton 同时含 EP001-SC0N 和裸 SC0N。
        bad_skeleton = script_skeleton({"locks": _locks(), "draft": BAD})
        self.assertIn("SC01", [s["id"] for s in bad_skeleton["scenes"]])
        restored = restore_script_locks(BAD, bad_skeleton)
        bare = [l for l in restored.splitlines() if l.strip().startswith("## SC")]
        self.assertEqual(bare, [])
        self.assertNotIn("**", restored)
        self.assertIn("出场：棕发少女", restored)
        self.assertIn("棕发少女：挺直脊背，呼吸就顺了。看，世界都开阔了。", restored)

    def test_restore_normalizes_and_restores_locks(self):
        skeleton = script_skeleton({"locks": _locks(), "draft": BAD})
        tampered = BAD.replace("（0s - 25s）", "（0s - 20s）", 1)
        restored = restore_script_locks(tampered, skeleton)
        self.assertIn("## EP001-SC01｜外·草地·日（0s - 25s）", restored)
        self.assertNotIn("0s - 20s", restored)
        errors = script_skeleton_failures(
            restored, script_skeleton({"locks": _locks(), "draft": restored})
        )
        self.assertEqual(errors, [])

    def test_restore_idempotent_on_normalized_draft(self):
        skeleton = script_skeleton({"locks": _locks(), "draft": BAD})
        once = restore_script_locks(BAD, skeleton)
        twice = restore_script_locks(once, script_skeleton({"locks": _locks(), "draft": once}))
        self.assertEqual(once, twice)


class EpPrefixInferenceTest(unittest.TestCase):
    def test_bare_heads_get_prefix_from_existing_ep_head(self):
        text = "## EP002-SC01｜内·屋·日（0s - 10s）\n\n出场：甲\n\n## SC02｜内·屋·日（10s - 20s）\n\n出场：乙\n"
        norm = normalize_script_format(text)
        self.assertIn("## EP002-SC02｜内·屋·日（10s - 20s）", norm)
        self.assertNotIn("## SC02", norm)

    def test_bare_heads_get_prefix_from_skeleton(self):
        text = "## SC01｜内·屋·日（0s - 10s）\n\n出场：甲\n"
        skeleton = {"scenes": [{"id": "EP003-SC09", "heading": "EP003-SC09｜内·屋·日（0s - 10s）"}]}
        norm = normalize_script_format(text, skeleton)
        self.assertIn("## EP003-SC01｜内·屋·日（0s - 10s）", norm)

    def test_bare_heads_default_ep001(self):
        text = "## SC01｜内·屋·日（0s - 10s）\n\n出场：甲\n"
        norm = normalize_script_format(text)
        self.assertIn("## EP001-SC01｜内·屋·日（0s - 10s）", norm)


class DialogueAttributionTest(unittest.TestCase):
    def test_dialogue_without_cast_falls_back_to_vo(self):
        text = "## EP001-SC01｜内·屋·日（0s - 10s）\n\n**台词：** 这是一句旁白。\n"
        norm = normalize_script_format(text)
        self.assertIn("旁白（VO）：这是一句旁白。", norm)

    def test_dialogue_uses_first_nested_character_not_prop(self):
        text = (
            "## EP001-SC01｜内·屋·日（0s - 10s）\n"
            "**出场：**\n- **道具：** 药盒\n- **角色：** 林遥\n\n"
            "**台词：** 放下。\n"
        )
        norm = normalize_script_format(text)
        self.assertIn("林遥：放下。", norm)
        self.assertIn("出场：林遥、药盒", norm)

    def test_already_attributed_dialogue_not_double_prefixed(self):
        text = (
            "## EP001-SC01｜内·屋·日（0s - 10s）\n"
            "出场：林遥\n\n**台词：** 林遥：放下。\n"
        )
        norm = normalize_script_format(text)
        self.assertIn("林遥：放下。", norm)
        self.assertNotIn("林遥：林遥：", norm)

    def test_embedded_multiple_speakers_split(self):
        # 台词字段嵌多个说话人 → 拆开各归，不错归首角色。
        text = (
            "## EP001-SC01｜内·屋·日（0s - 10s）\n"
            "出场：林遥、陈默\n\n**台词：** 林遥：走。陈默：等等。\n"
        )
        norm = normalize_script_format(text)
        self.assertIn("林遥：走。", norm)
        self.assertIn("陈默：等等。", norm)

    def test_multi_character_ambiguous_falls_back_to_vo(self):
        # 多角色且台词无说话人 → 保守回退旁白，不猜具体角色（避免错角色对口型）。
        text = (
            "## EP001-SC01｜内·屋·日（0s - 10s）\n"
            "出场：林遥、陈默\n\n**台词：** 放下。\n"
        )
        norm = normalize_script_format(text)
        self.assertIn("旁白（VO）：放下。", norm)
        self.assertNotIn("林遥：放下。", norm)
        self.assertNotIn("陈默：放下。", norm)


class EdgeCaseTest(unittest.TestCase):
    def test_no_scene_text_unchanged(self):
        text = "她把药盒放在桌上。"
        self.assertEqual(normalize_script_format(text), text)

    def test_empty_text_unchanged(self):
        self.assertEqual(normalize_script_format(""), "")
        self.assertEqual(normalize_script_format("   \n"), "   \n")

    def test_bold_inline_cast_compat(self):
        text = "## EP001-SC01｜内·屋·日（0s - 10s）\n\n**出场**：林遥\n\n▲ 林遥站立。\n"
        norm = normalize_script_format(text)
        self.assertIn("出场：林遥", norm)
        self.assertNotIn("**", norm)

    def test_inline_cast_with_props_preserved(self):
        text = "## EP001-SC01｜内·屋·日（0s - 10s）\n\n出场：林遥、药盒\n\n▲ 动作。\n"
        norm = normalize_script_format(text)
        self.assertIn("出场：林遥、药盒", norm)

    def test_real_fixture_file_if_present(self):
        fixture = Path(__file__).resolve().parent.parent / "data" / "web_projects" / "3b7b47dcc0f8" / "_内部_" / "剧本.md"
        if not fixture.exists():
            self.skipTest("real fixture not present")
        norm = normalize_script_format(fixture.read_text(encoding="utf-8"))
        self.assertNotIn("**", norm)
        self.assertIn("出场：棕发少女", norm)
        self.assertEqual(normalize_script_format(norm), norm)
        bare = [l for l in norm.splitlines() if l.strip().startswith("## SC")]
        self.assertEqual(bare, [])


if __name__ == "__main__":
    unittest.main()
