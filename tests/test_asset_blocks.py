"""Asset-block machine check keeps an inner ## section with its 图N heading."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "AI" / "skills" / "manju-laoli-skill" / "short-drama-director" / "scripts" / "check_asset_blocks.py"


def _checker():
    spec = importlib.util.spec_from_file_location("check_asset_blocks", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SHEET = """#### 图6 · 毓婷药盒

## 毓婷药盒道具设定图
整板固定 16:9 横版。
道具设定图。禁止手持。
正面视图。45° 侧视图。顶部俯视图。关键细节特写。

## 分镜
第 1 格：人在门口。
"""


class AssetBlockSplitTest(unittest.TestCase):
    def test_inner_prop_heading_stays_in_the_figure_and_storyboard_does_not(self):
        checker = _checker()
        blocks = checker.split_blocks(SHEET)
        self.assertEqual(len(blocks), 1)
        number, title, body = blocks[0]
        self.assertEqual(number, "6")
        self.assertIn("毓婷药盒", title)
        self.assertIn("16:9", body)
        self.assertIn("道具设定图", body)
        self.assertNotIn("第 1 格", body)
        self.assertEqual(checker.classify(title, body), "道具")
        errors, _warns = checker.check_block(number, title, body, "道具")
        self.assertFalse(any(line.startswith("A2 ") for line in errors), errors)

    def test_a_level_one_storyboard_heading_still_ends_the_block(self):
        checker = _checker()
        text = SHEET.replace("## 分镜", "# 分镜")
        _number, _title, body = checker.split_blocks(text)[0]
        self.assertIn("16:9", body)
        self.assertNotIn("第 1 格", body)

    def test_the_next_figure_still_ends_the_previous_block(self):
        checker = _checker()
        text = """#### 图1 · 胶囊

## 胶囊道具设定图
16:9
道具设定图

#### 图2 · 客厅（场景母版）
16:9 无人空镜
"""
        blocks = checker.split_blocks(text)
        self.assertEqual([item[0] for item in blocks], ["1", "2"])
        self.assertIn("道具设定图", blocks[0][2])
        self.assertNotIn("客厅", blocks[0][2])
        self.assertNotIn("胶囊", blocks[1][2])


class A5MainImageFalsePositiveTest(unittest.TestCase):
    """A5 只抓「正向把主图当格位」；否定句与模板警示句不是正向用法。

    实测 f7bce58dea8a 图9：⛔ 总数纪律里的「写成『主图 + 多视角图』会被模型按加法出成多格」
    是描述"要避免的病"，不是叫模型画主图，却被判「非否定用法」、改 3 轮也改不掉一个警告句。
    修法把这类警示/病灶句也摘掉；真正的危险用法（主图 当格位标签）仍被抓。
    """

    WARNING = ("⛔ 总数纪律（硬性）：不设独立大正面格、同一视角不得重复出现、不得出现第 5 格。"
               "（2026-10-12 与角色立绘同源病灶：写成「主图 + 多视角图」会被模型按加法出成多格。）")

    def _a5(self, body):
        checker = _checker()
        errors, _warns = checker.check_block("9", "空寂庭院（角色）", body, "角色")
        return [line for line in errors if line.startswith("A5 ")]

    def test_template_warning_sentence_is_not_a_positive_use(self):
        body = "全图共 4 格，不多不少。\n" + self.WARNING
        self.assertEqual([], self._a5(body), "模板警示句不该触发 A5")

    def test_negation_still_passes(self):
        body = "全图共 4 格。不设独立大主图、不得出现第 5 格。"
        self.assertEqual([], self._a5(body), "否定句仍应放行（既有行为不变）")

    def test_positive_grid_label_still_caught(self):
        body = "全图共 4 格。\n① 主图：正面全身，完整展示。\n② 侧面格。"
        self.assertTrue(self._a5(body), "真把主图当格位写仍必须被抓——检查不能被放宽")

    def test_consequence_clause_without_quote_also_scrubbed(self):
        body = "全图共 4 格。主图与四格并列会被模型按加法出成 5 格，避免。"
        self.assertEqual([], self._a5(body), "「主图…会被模型」后果句也是警示，不是正向用法")

    def test_real_figure9_block_no_longer_false_positives(self):
        body = ("空寂庭院，石板地面与枯树。\n格位：四格\n全图共 4 格，不多不少。\n"
                "- **① 正面格**：道具正对镜头。\n" + self.WARNING)
        self.assertEqual([], self._a5(body), "真实图9 形状（正面格 + 警示句）不该再报 A5")


if __name__ == "__main__":
    unittest.main()
