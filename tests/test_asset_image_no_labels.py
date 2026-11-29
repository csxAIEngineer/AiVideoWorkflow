"""fix/asset-image-no-labels: 生图提示词剥掉结构标签，保留构图语义。

真实 bug（服务器项目 fd1e9f4e9688）：场景母版资产 prompt 含「#### 图6·…母版 /
种类：场景母版 / 格位：整板 / 场景名称：…（资产图编号：图6）」，生图模型把这些
画成标签框 + 「Asset Grid 06」，视频模型再抄进成片帧。修复：生图前剥掉标签形式
的行，但保留「无人空场景」「网格构图」为自然指令，并明禁渲染文字。
"""

import unittest

from end.render.prompts import ASSET_NO_TEXT, image_prompt

MASTER = """#### 图6 · 虚拟演示空间·无时间（母版）
种类：场景母版
格位：整板
场景名称：虚拟演示空间·无时间（资产图编号：图6）
整板固定 16:9。
整板：简洁的室内空间，背景为浅色网格墙面，中央放置一把椅子。"""

GRID = """#### 图7 · 虚拟演示空间（九宫格）
种类：九宫格
格位：九宫格
全图共 9 格，不多不少。
格1：正面全景。
格2：左侧视角。"""


class AssetImageNoLabelsTest(unittest.TestCase):
    def test_master_labels_stripped_visual_kept(self):
        out = image_prompt({"prompt": MASTER})
        for label in ("#### 图6", "种类：", "格位：", "场景名称：", "资产图编号", "整板固定"):
            self.assertNotIn(label, out)
        self.assertIn("整板：简洁的室内空间", out)  # 视觉描述保留
        self.assertIn(ASSET_NO_TEXT, out)

    def test_master_keeps_empty_scene_instruction(self):
        out = image_prompt({"prompt": MASTER})
        self.assertIn("无人空场景", out)  # 场景母版语义保留

    def test_grid_keeps_composition_instruction(self):
        out = image_prompt({"prompt": GRID})
        self.assertIn("3×3 九宫格", out)  # 网格构图保留
        self.assertIn("格1：正面全景", out)
        self.assertNotIn("格位：", out)
        self.assertNotIn("#### 图7", out)
        self.assertIn(ASSET_NO_TEXT, out)

    def test_four_grid_composition(self):
        prompt = "#### 图1 · 女主（角色）\n种类：角色\n格位：四格\n格1：正面。\n格2：侧面。"
        out = image_prompt({"prompt": prompt})
        self.assertIn("2×2 四格", out)
        self.assertNotIn("种类：", out)

    def test_plain_prompt_unchanged(self):
        self.assertEqual(image_prompt({"prompt": "主体"}), "主体")
        self.assertEqual(image_prompt({"prompt": "纯白无缝影棚台面"}), "纯白无缝影棚台面")

    def test_no_text_directive_present_when_stripped(self):
        self.assertIn("不要画任何标题", image_prompt({"prompt": MASTER}))


if __name__ == "__main__":
    unittest.main()
