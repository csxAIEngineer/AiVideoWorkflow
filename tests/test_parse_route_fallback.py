"""SK-09: parse_route 缺模型行时兜底产品默认 h3，不再误走 Seedance 2.5。

locks 默认模型 h3（视频走万相 3.0），stage_runner.mount_header 恒带模型行；
``lock_brief`` 那一格自 p25-close 起写**路线包投影**（「出镜路线：<包 label>（单段最长…）」，
认不出包写「出镜路线：未选定」）：它是给人和模型看的文案，不是路由键。
所以简报里只有出镜说明、没有「模型：」行时，仍要落到 h3 小包，而不是 10 倍大的 Seedance 全包。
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
        # 出镜说明是包投影，不写「模型：」键；带这一行也不许把路由带偏。
        self.assertEqual(parse_route("出镜路线：Wan 3.0 30秒（单段最长 30 秒）")["model"], "h3")
        self.assertEqual(parse_route("出镜路线：未选定")["model"], "h3")
        # 连 label 自带厂商名的那条包（minih3-15 = 「MiniMax H3 15秒」）也只当文案、不当路由输入。
        self.assertEqual(parse_route("出镜路线：MiniMax H3 15秒（单段最长 15 秒）")["model"], "h3")
        self.assertEqual(parse_route("出镜路线：MiniMax H3 15秒（单段最长 15 秒）")["pack"], "wan3-30")

    def test_real_lock_brief_is_not_a_routing_input(self):
        """根 ``locks.lock_brief`` 的真简报：h3 / 空锁值不带「模型：」行 → 落 h3；带就必须认得。"""
        from locks import lock_brief

        for model, want in (("h3", "h3"), ("", "h3"), ("2.5", "2.5"), ("2.0", "2.0")):
            with self.subTest(model=model):
                brief = lock_brief({"model": model, "track": "1", "source": "1",
                                    "duration_seconds": 45})
                self.assertIn("出镜路线：", brief)
                self.assertEqual(parse_route(brief)["model"], want)
        # 给人看的出镜说明换了写法，路由侧只认「模型：」键这一处不变。
        seedance = lock_brief({"model": "2.0", "track": "1", "source": "1", "duration_seconds": 45})
        self.assertIn("模型：2.0", seedance)
        self.assertNotIn("模型：h3", lock_brief({"model": "h3", "track": "1", "source": "1"}))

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
