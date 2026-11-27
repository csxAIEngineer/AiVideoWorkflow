"""根治资产首检失败：机械格式行在首检前确定性补齐。

复现真实流程观察到的模型行为——角色/道具草稿省略 16:9、全图共 4 格、声纹锚、
道具设定图等版式事实。首检前补丁（patch_asset_phrases）须把这些程序-owned
短语补齐，使 check_asset_blocks 首检直接通过，不再依赖事后 _rule_repair。
"""

import tempfile
import unittest
from pathlib import Path

from end.gates import check_asset_blocks
from end.stage_runner import patch_asset_phrases

# 模型典型草稿：有创意描述，但省略机械版式行（与真实运行首检 FAIL 签名一致）。
ROLE_DRAFT = """#### 图1 · 菜花（角色）
种类：角色
格位：四格
格1：浅色短毛猫，巨大圆眼，青绿色虹膜，厚涂高对比阴影。
格2：侧面坐姿。
格3：背面。
格4：面部特写。
"""
PROP_DRAFT = """#### 图1 · 滴眼液（道具）
种类：道具
格位：四格
格1：海露滴眼液瓶身，蓝白标签。
格2：45° 侧视图。
格3：顶部俯视图。
格4：关键细节特写。
"""


def _check(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "assets.md"
        path.write_text(text, encoding="utf-8")
        return check_asset_blocks(path)


class AssetFirstCheckTest(unittest.TestCase):
    def test_role_draft_fails_before_patch(self):
        code, report = _check(ROLE_DRAFT)
        self.assertNotEqual(code, 0)
        self.assertIn("16:9", report)
        self.assertIn("全图共 4 格", report)
        self.assertIn("声纹", report)

    def test_role_draft_passes_first_check_after_patch(self):
        patched = patch_asset_phrases(ROLE_DRAFT, classify=lambda pieces: ["角色"] * len(pieces))
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_prop_draft_passes_first_check_after_patch(self):
        # 道具草稿缺 16:9 与「道具设定图」标识（正面视图等字段模型已写）。
        draft = PROP_DRAFT.replace("格2：45° 侧视图。", "格2：侧面。")
        code, _report = _check(draft)
        self.assertNotEqual(code, 0)
        patched = patch_asset_phrases(draft, classify=lambda pieces: ["道具"] * len(pieces))
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_patch_is_idempotent(self):
        once = patch_asset_phrases(ROLE_DRAFT, classify=lambda pieces: ["角色"] * len(pieces))
        twice = patch_asset_phrases(once, classify=lambda pieces: ["角色"] * len(pieces))
        self.assertEqual(once, twice)

    def test_existing_phrases_not_duplicated(self):
        full = ROLE_DRAFT + "整板固定 16:9。\n全图共 4 格，不多不少。\n图底声纹锚：波形。\n"
        patched = patch_asset_phrases(full, classify=lambda pieces: ["角色"] * len(pieces))
        self.assertEqual(patched.count("整板固定 16:9"), 1)
        self.assertEqual(patched.count("全图共 4 格"), 1)
        self.assertEqual(patched.count("图底声纹锚"), 1)


if __name__ == "__main__":
    unittest.main()
