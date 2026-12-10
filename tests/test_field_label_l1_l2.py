"""L1（字段名单一真源）+ L2（位置判定）——治「字段行被当成说话人」这一类误报。

根因与三层修法见 `docs/script-field-label-ambiguity.md`。三个实测实例（同一形状）：

| 原文 | 被读成的说话人 | 项目 |
|---|---|---|
| `00:00 - 00:05 [静]` | `00` | 813f56c83fe6 |
| `钩子：暴雨中，…` | `钩子` | 837bddcff9dd |
| `段缝衔接：末帧定格承接（…）` | `段缝衔接` | 3d2f7dc06aa7 |

L1 把五张各自维护的词表收成一份注册表（**匹配语义不变**：精确 / 前缀），
L2 让台词只在对白栏内才算（含义由**结构**承载，不由词汇承载）。

这两层都**不是**根治：未登记的新字段名若紧跟在对白行之后、中间没有已知字段隔开，
仍会被误读。根治要 L3（格式消歧），已决定暂缓。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import Agents.workers.script_skeleton as skeleton  # noqa: E402
import end.gates as gates  # noqa: E402
import end.hook as hook  # noqa: E402
from extensibility import (  # noqa: E402
    FEED_SECTION_NAMES,
    SCRIPT_FIELD_NAMES,
    TECH_FIELD_PREFIXES,
    is_feed_section,
    is_narration_speaker,
    is_script_field,
    is_structural_speaker,
    is_tech_field,
)


def speakers(body, cast=""):
    scene = {"id": "EP001-SC01", "heading": "EP001-SC01", "cast": cast, "body": body}
    return [item["name"] for item in skeleton.scene_speaker_cast_issues(scene)]


class L1SingleSourceTest(unittest.TestCase):
    """五张表收成一份；消费者不再各自维护词表。"""

    def test_a_consumers_no_longer_keep_their_own_tables(self):
        for module, names in ((skeleton, ("_FIELD_LABELS", "_NON_DIALOGUE_FIELD",
                                          "_NARRATION_SPEAKER")),
                              (hook, ("_FEED_FIELD_END",)),
                              (gates, ("_FEED_FIELD_HEADS",))):
            for name in names:
                self.assertFalse(hasattr(module, name),
                                 "%s 还留着本地词表 %s：L1 就白做了" % (module.__name__, name))

    def test_b_matching_semantics_are_preserved(self):
        # 精确 vs 前缀：这两条是旧行为的形状，合并时不能顺手改掉
        self.assertTrue(is_script_field("情绪"))
        self.assertFalse(is_script_field("情绪一"), "剧本字段是精确匹配")
        self.assertTrue(is_tech_field("气泡特效一"), "技术字段是前缀匹配")
        self.assertFalse(is_tech_field("林萧"))

    def test_c_the_overlap_is_explicit_not_accidental(self):
        """`字幕` 同时是技术字段与旁白说话人——如实记录，调用方自己决定先问哪个。"""
        self.assertTrue(is_tech_field("字幕"))
        self.assertTrue(is_narration_speaker("字幕"))

    def test_d_feed_sections_are_the_union_of_the_two_old_tables(self):
        # 旧 hook 表认 资产/时长/情绪/出场，旧 gates 表认 台词/duration——各漏一半
        for name in ("台词", "duration", "资产", "时长", "情绪", "出场", "总体描述", "分镜"):
            self.assertIn(name, FEED_SECTION_NAMES, "并集里缺 %s" % name)
            self.assertTrue(is_feed_section(name + "："))
        self.assertFalse(is_feed_section("林萧："), "真人名不是栏名")

    def test_e_real_characters_are_never_fields(self):
        for name in ("林萧", "李清照（年少）", "同学乙", "主角"):
            self.assertFalse(is_script_field(name) or is_tech_field(name)
                             or is_narration_speaker(name) or is_structural_speaker(name),
                             "误伤真人名：%s" % name)


class L2PositionTest(unittest.TestCase):
    """台词只在对白栏内才算；栏外的 `X：Y` 一律是字段行。"""

    def test_f_fields_outside_the_dialogue_section_stop_being_speakers(self):
        body = ("对白：\n林萧：完了！\n情绪：紧张\n"
                "段缝衔接：末帧定格承接（定格于暮年女子低头沉思侧影）")
        self.assertEqual([], speakers(body, "林萧"),
                         "栏外字段不该再被当成说话人")

    def test_g_a_speaker_inside_the_section_is_still_checked(self):
        """放宽只针对栏外字段——栏内"说话人不在出场"这道门必须仍有牙齿。"""
        self.assertEqual(["女主"], speakers("对白：\n林萧：完了！\n女主：走。", "林萧"))

    def test_h_no_dialogue_section_falls_back_to_the_old_behavior(self):
        """没有 `对白：` 栏时不猜：退回扫全文，行为与改前一致。"""
        self.assertIsNone(skeleton._dialogue_section_lines("林萧：完了！\n情绪：紧张"))
        self.assertEqual(["女主"], speakers("林萧：完了！\n女主：走。", "林萧"))

    def test_i_inline_dialogue_on_the_head_line_counts(self):
        self.assertEqual(["女主"], speakers("对白：林萧：完了！\n女主：走。\n情绪：紧张", "林萧"))

    def test_j_section_ends_at_a_known_field_or_a_heading(self):
        self.assertEqual(["林萧：完了！"],
                         skeleton._dialogue_section_lines("对白：\n林萧：完了！\n情绪：紧张"))
        self.assertEqual(["林萧：完了！"],
                         skeleton._dialogue_section_lines("对白：\n林萧：完了！\n## 下一场"))

    def test_k_entries_carry_no_dialogue_text_so_nothing_can_be_lost(self):
        """L2 只影响说话人/出场判据：条目只有 name/channel，不带台词原文。"""
        for entry in skeleton._scene_speaker_entries("对白：\n林萧：完了！"):
            self.assertEqual({"name", "channel"}, set(entry))

    def test_l_the_three_real_cases(self):
        self.assertEqual([], speakers("对白：\n主角：稳住！\n00:00 - 00:05 [静]", "主角"),
                         "时间码实例")
        self.assertEqual([], speakers("对白：\n主角：稳住！\n钩子：暴雨中，两人对峙", "主角"),
                         "钩子实例")


class L2ResidualGapTest(unittest.TestCase):
    """如实记录 L2 治不了的那一格——不假装修好了。"""

    def test_m_an_unregistered_field_right_after_dialogue_still_misleads(self):
        body = "对白：\n林萧：完了！\n新字段名没人登记：随便写点什么"
        self.assertEqual(["新字段名没人登记"], speakers(body, "林萧"),
                         "这一格仍会误报——它就是 L3（格式消歧）要治的")


if __name__ == "__main__":
    unittest.main()
