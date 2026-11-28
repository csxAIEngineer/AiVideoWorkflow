"""#1 角色音色标签占位化回归。

旧补丁在角色缺「≤8 词」字样时补中文指针句「【≤8 词音色速览标签】沿用本块
已写的音色描述。」——机检 A4 只查字样存在，占位句即过；真出图时图底唯一
入图文字（≤8 词英文速览标签，技能 character-portrait-templates.md §四/§七）
缺失。现在补丁从块内已有音色描述生成真实英文标签：英文标签字段/英文
Voice Description 提取核心词，中文描述映射常见音色英文词，都没有时给中性
英文兜底标签；旧占位句出现即原位替换。其它补行（16:9/全图共4格/声纹/
五官/fifth panel）不受影响，补丁保持幂等。
"""

import re
import tempfile
import unittest
from pathlib import Path

from end.gates import check_asset_blocks
from end.stage_runner import (
    _VOICE_FALLBACK_LABEL,
    _VOICE_LABEL_HEAD,
    _VOICE_PLACEHOLDER,
    _patch_asset_block,
    patch_asset_phrases,
)

# 真实样本（output/real-flow-check/58a8ad3c2c77/asset.md 菜花块）的紧凑版：
# 角色块没有任何音色描述，旧补丁留下的是中文指针句。
CAIHUA_BLOCK = "\n".join(
    (
        "#### 图1 · 菜花（角色）",
        "种类：角色",
        "格位：四格",
        "格1：【面部特写】浅色短毛猫，巨大圆眼，青绿色虹膜，厚涂高对比阴影。",
        "格2：【无脸正面全身】头部完整入画但面部不刻画五官。",
        "格3：【无脸侧面全身】侧视角度，背部曲线与尾部走向。",
        "格4：【无脸背面全身】后背毛发流向与臀部线条。",
        _VOICE_PLACEHOLDER,
        "【五官 10 项锁定】面部结构以本块已写的头部与脸部描述为准。",
        "extra fifth panel, five-panel layout, different face, second face",
        "16:9",
        "全图共 4 格",
        "声纹",
    )
)

BARE_ROLE = "\n".join(
    (
        "#### 图1 · 菜花（角色）",
        "种类：角色",
        "格位：四格",
        "格1：浅色短毛猫，巨大圆眼，青绿色虹膜，厚涂高对比阴影。",
        "格2：侧面坐姿。",
        "格3：背面。",
        "格4：面部特写。",
    )
)


def _label_of(text):
    """补丁行里的英文标签本体。"""
    for line in str(text).splitlines():
        if line.startswith(_VOICE_LABEL_HEAD):
            return line[len(_VOICE_LABEL_HEAD):].strip()
    return None


def _check(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "assets.md"
        path.write_text(text, encoding="utf-8")
        return check_asset_blocks(path)


class VoiceLabelTest(unittest.TestCase):
    def assertRealEnglishLabel(self, text):
        label = _label_of(text)
        self.assertIsNotNone(label, text)
        self.assertRegex(label, r"^[A-Za-z][A-Za-z ,'-]*$")
        self.assertLessEqual(len(label.split()), 8)
        self.assertNotIn("沿用", label)
        return label

    def test_bare_role_gets_a_real_english_label_not_a_pointer(self):
        patched = _patch_asset_block(BARE_ROLE, kind="角色")
        label = self.assertRealEnglishLabel(patched)
        self.assertEqual(label, _VOICE_FALLBACK_LABEL)
        self.assertNotIn(_VOICE_PLACEHOLDER, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_stored_placeholder_is_replaced_in_place(self):
        patched = _patch_asset_block(CAIHUA_BLOCK, kind="角色")
        self.assertNotIn(_VOICE_PLACEHOLDER, patched)
        self.assertRealEnglishLabel(patched)
        # 原位替换：标签行仍在五官行之前，其它补行一行不少。
        self.assertLess(patched.index(_VOICE_LABEL_HEAD), patched.index("【五官 10 项锁定】"))
        for phrase in ("16:9", "全图共 4 格", "声纹", "五官 10 项锁定", "fifth panel", "different face"):
            self.assertIn(phrase, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_english_label_field_is_extracted_and_normalized(self):
        body = BARE_ROLE + "\nVoice Description Label: deep, gravelly, feigned-weak voice, sharp eyes\n"
        patched = _patch_asset_block(body, kind="角色")
        label = self.assertRealEnglishLabel(patched)
        for word in ("deep", "gravelly", "feigned-weak", "voice"):
            self.assertIn(word, label)
        self.assertNotIn("sharp eyes", label)  # 非音色核心词不入标签

    def test_english_voice_description_yields_core_words(self):
        body = BARE_ROLE + (
            "\nVoice Description: A female voice, medium pitch, variable speed "
            "(soft and gentle shifting to sharp and mocking). Ideal for short drama.\n"
        )
        patched = _patch_asset_block(body, kind="角色")
        label = self.assertRealEnglishLabel(patched)
        self.assertIn("female", label)
        self.assertIn("medium pitch", label)
        self.assertTrue(label.endswith("voice"))

    def test_chinese_description_maps_to_english_words(self):
        body = BARE_ROLE + "\n音色：低沉沙哑，慵懒自信，男声。\n"
        patched = _patch_asset_block(body, kind="角色")
        label = self.assertRealEnglishLabel(patched)
        for word in ("deep", "gravelly", "lazy", "confident", "male", "voice"):
            self.assertIn(word, label)

    def test_chinese_label_field_without_english_gets_a_mapped_label(self):
        body = BARE_ROLE + "\n音色速览：低沉沙哑\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertIn("≤8 词音色速览", patched)  # 既有改名契约保持
        label = self.assertRealEnglishLabel(patched)
        self.assertIn("deep", label)
        self.assertIn("gravelly", label)

    def test_english_label_field_with_marker_rename_stays_unchanged(self):
        body = "#### 图4 · 女主角色四格纯图板\n全图共 4 格。音色速览：soft\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertIn("≤8 词音色速览：soft", patched)
        self.assertIsNone(_label_of(patched))  # 已有英文音色词，不再另补一行

    def test_model_written_label_with_marker_is_untouched(self):
        body = BARE_ROLE + "\n【≤8 词音色速览标签】deep, gravelly voice\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertEqual(patched.count("【≤8 词音色速览标签】"), 1)
        self.assertIn("【≤8 词音色速览标签】deep, gravelly voice", patched)
        self.assertIsNone(_label_of(patched))

    def test_long_description_is_capped_at_eight_words(self):
        body = BARE_ROLE + "\n音色：低沉沙哑清亮温柔甜美慵懒自信紧张苍老男声。\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertRealEnglishLabel(patched)

    def test_patch_is_idempotent_for_every_voice_shape(self):
        bodies = (
            BARE_ROLE,
            CAIHUA_BLOCK,
            BARE_ROLE + "\n音色：低沉沙哑，慵懒自信。\n",
            BARE_ROLE + "\nVoice Description: A female voice, medium pitch.\n",
            BARE_ROLE + "\n音色速览：soft\n",
            BARE_ROLE + "\n音色速览：低沉沙哑\n",
        )
        for body in bodies:
            once = _patch_asset_block(body, kind="角色")
            twice = _patch_asset_block(once, kind="角色")
            self.assertEqual(once, twice, body)

    def test_other_role_fill_lines_survive(self):
        patched = _patch_asset_block(BARE_ROLE, kind="角色")
        for phrase in (
            "整板固定 16:9",
            "全图共 4 格",
            "图底声纹锚",
            "五官 10 项锁定",
            "extra fifth panel",
            "different face",
        ):
            self.assertIn(phrase, patched)

    def test_prop_and_grid_blocks_get_no_voice_label(self):
        prop = "#### 图2 · 滴眼液（道具）\n道具设定图\n正面视图\n45° 侧视图\n顶部俯视图\n关键细节特写\n"
        patched_prop = _patch_asset_block(prop, kind="道具")
        self.assertIsNone(_label_of(patched_prop))
        self.assertNotIn("音色", patched_prop)
        grid = "#### 图3 · 客厅九宫格\n16:9\n全图共 9 格\n【场景定位】客厅\n【九宫格内容分配】逐格\n"
        patched_grid = _patch_asset_block(grid, kind="九宫格")
        self.assertIsNone(_label_of(patched_grid))

    def test_patch_asset_phrases_end_to_end(self):
        draft = BARE_ROLE + "\n\n#### 图2 · 滴眼液（道具）\n格1：瓶身。\n"
        patched = patch_asset_phrases(draft, classify=lambda pieces: ["角色", "道具"])
        blocks = re.split(r"(?m)^#### ", patched)
        role = next(block for block in blocks if block.startswith("图1"))
        prop = next(block for block in blocks if block.startswith("图2"))
        self.assertRealEnglishLabel(role)
        self.assertNotIn("音色", prop)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_waveform_line_is_not_a_voice_description(self):
        # 声纹锚行含「声纹」不含音色词，不能从中英混排里误提标签。
        body = BARE_ROLE + "\n图底声纹锚：波形非文字。\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertEqual(self.assertRealEnglishLabel(patched), _VOICE_FALLBACK_LABEL)


if __name__ == "__main__":
    unittest.main()
