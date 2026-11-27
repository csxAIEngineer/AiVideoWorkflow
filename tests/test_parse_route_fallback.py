"""SK-09: parse_route 缺模型行时兜底产品默认 h3，不再误走 Seedance 2.5。

locks 默认模型 h3（视频走万相 3.0），stage_runner.mount_header 恒带模型行；
但 lock_brief 对 h3/空模型只写「出镜：MiniMax H3」（非「模型：」键），
任何缺「模型：」行的简报都应落到 h3 小包，而不是 10 倍大的 Seedance 全包。
"""

import unittest

from AI.skills.registry import (
    load_skill_pack,
    merge_prompt,
    parse_route,
    suite_files,
)


class ParseRouteFallbackTest(unittest.TestCase):
    def test_missing_model_line_falls_back_to_h3(self):
        self.assertEqual(parse_route("")["model"], "h3")
        self.assertEqual(parse_route("赛道：1\n来源：1\n动作档：none")["model"], "h3")
        # lock_brief 的 h3 行是「出镜：MiniMax H3」，不是「模型：」键。
        self.assertEqual(parse_route("出镜：MiniMax H3")["model"], "h3")

    def test_explicit_model_line_still_wins(self):
        self.assertEqual(parse_route("模型：Seedance 2.5")["model"], "2.5")
        self.assertEqual(parse_route("模型：Seedance 2.0")["model"], "2.0")
        self.assertEqual(parse_route("模型：MiniMax H3")["model"], "h3")
        self.assertEqual(parse_route("模型：2.5")["model"], "2.5")
        self.assertEqual(parse_route("阶段：P4\n模型：2.0\n任务：提示词封装")["model"], "2.0")
        # 头部被非路由键「素材来源」截断时，简写模型行仍须识别（不落兜底）。
        self.assertEqual(parse_route("赛道：1\n素材来源：1\n模型：2.5")["model"], "2.5")
        self.assertEqual(parse_route("赛道：1\n素材来源：1\n模型：2.0")["model"], "2.0")
        self.assertEqual(parse_route("赛道：1\n素材来源：1\n模型：h3")["model"], "h3")

    def test_model_less_p4_pack_is_the_wan_pack_not_seedance(self):
        pack = load_skill_pack(context="阶段：P4\n赛道：1\n来源：1", stage="P4")
        self.assertIn("# sd-feed-engine/SKILL.md", pack)
        self.assertIn("# short-drama-director/references/wan-adapter.md", pack)
        self.assertNotIn("# short-drama-director/references/model-adapters.md", pack)
        self.assertNotIn("# sd-feed-engine/references/feed-mode-and-gates.md", pack)
        self.assertNotIn("# short-drama-director/references/h3-adapter.md", pack)
        # h3 小包远小于 Seedance 全包（旧兜底会加载 ≈107,982 字符）。
        self.assertLess(len(pack), 30000)

    def test_model_less_feed_files_lead_with_the_wan_adapter(self):
        files = suite_files("feed", "阶段：P4\n赛道：1\n来源：1\n任务：提示词封装")
        self.assertEqual(files, [
            "short-drama-director/references/wan-adapter.md",
            "sd-feed-engine/SKILL.md",
        ])

    def test_model_less_feed_merge_uses_the_wan_formula(self):
        prompt = merge_prompt("feed", "")
        self.assertIn("万相官方公式", prompt)
        self.assertIn("最后一刀不超过 30 秒", prompt)
        self.assertNotIn("[Shot 2] At 00:04.000", prompt)
        # 显式 Seedance 简报仍走 [Shot N] At 语法，兜底改动不影响显式路由。
        seedance = merge_prompt("feed", "模型：Seedance 2.0")
        self.assertIn("[Shot 2] At 00:04.000", seedance)
        self.assertNotIn("万相官方公式", seedance)


if __name__ == "__main__":
    unittest.main()
