"""fix/script-cast-bold: 出场/道具的 markdown 加粗写法要能识别。

真实 bug（本机 03fd468d90ab）：模型把出场写成「**出场**：林遥」（markdown 加粗），
_CAST_LINE(^出场) 匹配不到带 * 的行 → 误报「场次缺出场」，资产骨架也提不到角色。
修复：script_skeleton._cast_from_body 与 asset_skeleton._cast_items 匹配前去掉 *。
"""

import unittest

from Agents.workers.script_skeleton import _cast_from_body, _scene_speakers, parse_script_scenes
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

    def test_sound_effect_not_a_speaker(self):
        # 【音效】环境音：… 是声音标注，不是对白说话人（曾误报「未出现在出场名单」）。
        body = "【音效】环境音：微风拂过草地声。\n林遥（低声）：不能再凑合了。\n▲ 动作描述。"
        self.assertEqual(_scene_speakers(body), ["林遥"])

    def test_technical_fields_not_speakers(self):
        # 特写/特效/前景遮挡/底部小字合规提示/气泡特效N/字幕浮现 是制作标注，非说话人。
        body = (
            "特写：脸上泛起红色光晕。\n特效：红色蔓延。\n前景遮挡：手臂半透明。\n"
            "底部小字合规提示：内容仅供参考。\n气泡特效一：背太弱拉不住？\n字幕浮现：守住机会。\n"
            "林遥（轻笑）：走吧。\n同学乙（欢呼）：太好了！"
        )
        self.assertEqual(_scene_speakers(body), ["林遥", "同学乙"])

    def test_inner_monologue_is_narration_not_speaker(self):
        body = "内心独白（冷峻）：过敏发作，自动隐身。\n林遥：走。"
        self.assertEqual(_scene_speakers(body), ["林遥"])

    def test_action_sentence_with_punctuation_not_speaker(self):
        # 含句读的长动作描述句不是说话人。
        body = "林遥缩在角落，低头看手机。屏幕高亮显示：“明日答辩通知”。\n林遥：嗯。"
        self.assertEqual(_scene_speakers(body), ["林遥"])


if __name__ == "__main__":
    unittest.main()
