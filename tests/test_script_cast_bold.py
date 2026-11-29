"""fix/script-cast-bold: 出场/道具的 markdown 加粗写法要能识别。

真实 bug（本机 03fd468d90ab）：模型把出场写成「**出场**：林遥」（markdown 加粗），
_CAST_LINE(^出场) 匹配不到带 * 的行 → 误报「场次缺出场」，资产骨架也提不到角色。
修复：script_skeleton._cast_from_body 与 asset_skeleton._cast_items 匹配前去掉 *。
"""

import unittest

from Agents.workers.script_skeleton import _cast_from_body, parse_script_scenes
from Agents.workers.asset_skeleton import _cast_items

SCRIPT = """# 第001集

## EP001-SC01｜外·草地·日（0s - 15s）

**出场**：林遥

▲ 林遥站立。

## EP001-SC02｜外·草地·日（15s - 35s）

**出场**：林遥, P1

**道具**：P1

▲ 林遥演示。
"""


class CastBoldTest(unittest.TestCase):
    def test_bold_cast_parsed(self):
        names, _raw = _cast_from_body("**出场**：林遥, P1")
        self.assertEqual(names, ["林遥", "P1"])

    def test_plain_cast_still_parsed(self):
        names, _raw = _cast_from_body("出场：林遥")
        self.assertEqual(names, ["林遥"])

    def test_scenes_have_cast_names(self):
        scenes = parse_script_scenes(SCRIPT)
        for scene in scenes:
            self.assertTrue(scene.get("cast_names"), scene.get("id"))

    def test_asset_extraction_with_bold(self):
        chars, props = _cast_items(SCRIPT)
        self.assertIn("林遥", chars)
        self.assertIn("P1", chars)


if __name__ == "__main__":
    unittest.main()
