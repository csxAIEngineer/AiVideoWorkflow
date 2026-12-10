"""钩子是结构标记，**不能当说话人**——两刀：渲染层不念 + 两道机检拦住。

实测项目 `837bddcff9dd`（武侠 45 秒）成片里冒出一段旁白，用户问的是
「『暴雨夜，深山古刹。青衫剑客与独臂武僧在石阶两端对峙』这个总体描述怎么变成旁白了」。
查下来**不是总体描述被念**，链条是：

1. 立项锁了 `hook_required=True`（钩子 = 前 10 秒抓点）
2. 分镜格式里**没有钩子栏**，模型把它塞进对白栏：`对白：钩子：暴雨中，…`
3. 对白保全门把它当台词，逼它必须进封装稿（「对白被压缩：封装稿缺少「钩子：…」」）
4. 提交时 `prompts.py` 把它渲染成 **「钩子在画内开口，口型只跟这一句…[Chinese] …」**
   ——说话人字面就是「钩子」，厂商被要求让这个"角色"开口
5. 那句话的内容就是总体描述第一句的改写，念出来就是旁白

本文件钉两件事：
- **第二刀**：渲染层不再把 speaker=钩子 当台词（连已落盘的老 spec 也不再念）
- **第四刀**：分镜机检与封装机检都拦住，并给出**只说真话**的修订文案
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from end.gates import (  # noqa: E402
    feed_dialogue_lines,
    storyboard_dialogue_lines,
    structural_speaker_offenders,
    structural_speaker_report,
)
from end.render.prompts import _explicit_lines, spoken_lines  # noqa: E402
from extensibility import is_structural_speaker  # noqa: E402

HOOK_LINE = "钩子：暴雨中，青衫剑客与独臂武僧在石阶两端静止对视，仅余雨声与铃声。"


class StructuralSpeakerPredicateTest(unittest.TestCase):
    def test_a_only_the_marker_counts(self):
        self.assertTrue(is_structural_speaker("钩子"))
        for name in ("林萧", "主角", "钩子戏", "老钩子", "", None):
            self.assertFalse(is_structural_speaker(name), "误伤：%r" % (name,))


class RenderLayerNeverSpeaksTheHookTest(unittest.TestCase):
    """第二刀：渲染层不念——这一刀连**已经落盘的老 spec** 也救得回来。"""

    def test_b_explicit_lines_drops_the_hook_speaker(self):
        self.assertEqual([], _explicit_lines(HOOK_LINE))

    def test_c_real_dialogue_is_untouched(self):
        got = _explicit_lines("林萧：完了！\n%s\n女主：这是什么？" % HOOK_LINE)
        self.assertEqual([("林萧", "完了！"), ("女主", "这是什么？")],
                         [(item["speaker"], item["line"]) for item in got])

    def test_d_script_side_also_refuses_the_marker(self):
        script = "==钩子：暴雨中，两人对峙==\n==女主：来了=="
        self.assertEqual([("女主", "来了")],
                         [(item["speaker"], item["line"]) for item in spoken_lines(script)])


class GatesBlockTheHookSpeakerTest(unittest.TestCase):
    """第四刀：两道机检都拦。"""

    def test_e_storyboard_dialogue_field_is_blocked(self):
        board = "## S01\n动作：两人对峙\n时长：2\n对白：%s\n旁白：无\n" % HOOK_LINE
        offenders = structural_speaker_offenders(storyboard_dialogue_lines(board))
        self.assertEqual([("钩子", HOOK_LINE.split("：", 1)[1])], offenders)

    def test_f_feed_dialogue_field_is_blocked(self):
        feed = "## 【封装单元 1/1】\nduration: 45\n台词:\n无台词\n%s\n音效 / BGM:\n雨声\n" % HOOK_LINE
        offenders = structural_speaker_offenders(feed_dialogue_lines(feed))
        self.assertEqual(1, len(offenders))
        self.assertEqual("钩子", offenders[0][0])

    def test_g_the_real_project_is_caught_at_both_stages(self):
        folder = os.path.join(REPO, "data", "web_projects", "837bddcff9dd", "_内部_")
        if not os.path.isdir(folder):
            self.skipTest("实测项目不在盘上")
        with open(os.path.join(folder, "feed.md"), encoding="utf-8") as handle:
            feed = handle.read()
        with open(os.path.join(folder, "分镜.md"), encoding="utf-8") as handle:
            board = handle.read()
        self.assertTrue(structural_speaker_offenders(feed_dialogue_lines(feed)),
                        "封装稿这一格必须被拦住")
        self.assertTrue(structural_speaker_offenders(storyboard_dialogue_lines(board)),
                        "分镜这一格必须被拦住")

    def test_h_a_hook_line_outside_the_dialogue_field_is_not_flagged(self):
        """钩子写在台词栏**外面**是合法的（剧本层字段），不许越界拦。"""
        feed = ("## 【封装单元 1/1】\nduration: 45\n台词:\n林萧：完了！\n"
                "音效 / BGM:\n雨声\n负向清单:\n不要字幕\n%s\n" % HOOK_LINE)
        self.assertEqual([], structural_speaker_offenders(feed_dialogue_lines(feed)),
                         "台词栏外面的钩子行不该算违规")

    def test_i_ordinary_dialogue_passes(self):
        feed = "## 【封装单元 1/1】\nduration: 45\n台词:\n林萧：完了！\n音效 / BGM:\n雨声\n"
        self.assertEqual("", structural_speaker_report(
            structural_speaker_offenders(feed_dialogue_lines(feed)), "封装稿台词栏"))


class FixHintTellsTheTruthTest(unittest.TestCase):
    """修订文案不许承诺还不存在的字段。"""

    def _hint(self, where):
        return structural_speaker_report([("钩子", "暴雨中，两人对峙")], where)

    def test_j_storyboard_hint_does_not_promise_a_hook_field(self):
        text = self._hint("分镜对白栏")
        self.assertIn("EXT-HOOK-02", text)
        self.assertIn("删掉", text)
        self.assertNotIn("写进钩子栏", text,
                         "分镜格式里没有钩子栏，指过去会让模型照做找不到栏、下一轮同样 FAIL")

    def test_k_feed_hint_says_the_feed_does_not_need_it(self):
        text = self._hint("封装稿台词栏")
        self.assertIn("封装稿不需要钩子行", text)
        self.assertIn("删掉", text)

    def test_l_the_hint_names_the_real_consequence(self):
        text = self._hint("封装稿台词栏")
        self.assertIn("在画内开口", text, "必须说清会被渲染成什么，否则模型不知道严重性")
        self.assertIn("旁白", text)


if __name__ == "__main__":
    unittest.main()
