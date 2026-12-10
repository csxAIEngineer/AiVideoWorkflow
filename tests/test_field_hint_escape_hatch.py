"""A（提示词指向【字段名】逃生口）+ B（登记实测到的字段名）。

实测项目 `073527ea50a0`：`视觉基调` 与 `段缝处理` 被当成说话人，报「未出现在出场名单」。
这是同一类误报的第 4 个实例，而 **L2 没能拦住它**——因为那个剧本**没有 `对白：` 栏**，
走的是兜底（扫全文）。实测 6 个项目里只有 1 个有 `对白：` 栏，所以 L2 的覆盖率是 1/6，
不是"天然免疫"。

A 的关键约束：**提示词承诺的逃生口必须真的存在**。
上一轮我写过"就写进钩子栏"，而分镜格式里根本没有钩子栏——模型照做找不到栏、
下一轮同样 FAIL。所以这里用测试钉住「`【字段名】内容` 确实会被解析器跳过」。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents.workers.script_skeleton import scene_speaker_cast_issues  # noqa: E402
from extensibility import is_script_field  # noqa: E402

CAST = "李清照（年少）、海棠花枝"


def issues(body, cast=CAST):
    scene = {"id": "EP001-SC01", "heading": "EP001-SC01", "cast": cast, "body": body}
    return scene_speaker_cast_issues(scene)


class BRegisteredNamesTest(unittest.TestCase):
    def test_a_the_three_observed_field_names_are_registered(self):
        for name in ("段缝衔接", "段缝处理", "视觉基调"):
            self.assertTrue(is_script_field(name), "%s 该登记" % name)

    def test_b_the_real_project_shape_no_longer_trips(self):
        body = ("视觉基调：暖黄 -> 冷调过渡。\n出场：%s\n"
                "李清照（年少，轻缓低语）：昨夜雨疏风骤。\n段缝处理：末帧定格承接。" % CAST)
        self.assertEqual([], [i["name"] for i in issues(body)])

    def test_c_real_characters_are_still_checked(self):
        """登记字段名不许顺带放松真门：不在出场的角色说话仍然要报。"""
        got = [i["name"] for i in issues("对白：\n林萧：完了！\n女主：走。", "林萧")]
        self.assertEqual(["女主"], got)


class AHintPointsAtARealEscapeHatchTest(unittest.TestCase):
    def test_d_the_hint_names_the_bracket_form(self):
        text = issues("新字段名：随便写点什么")[0]["text"]
        self.assertIn("【新字段名】", text, "提示词必须给出可执行的改写形式")
        self.assertIn("【音效】", text, "并指到本稿已有的同款写法，模型才知道这不是新发明")

    def test_e_the_bracket_form_really_is_skipped(self):
        """**提示词不许撒谎**：承诺的逃生口必须真的有效。"""
        self.assertEqual([], [i["name"] for i in issues("【新字段名】随便写点什么")],
                         "解析器必须跳过【】开头的行——否则提示词就是骗人的")

    def test_f_the_hint_warns_against_the_oscillation(self):
        text = issues("新字段名：随便写点什么")[0]["text"]
        self.assertIn("不要把字段名写进出场名单", text)
        self.assertIn("幽灵角色", text, "必须说清后果，否则模型会照旧往出场名单里塞")

    def test_g_the_legitimate_options_are_kept(self):
        text = issues("新字段名：随便写点什么")[0]["text"]
        self.assertIn("出场：", text, "真台词的合法出路不能被删掉")
        self.assertIn("（O.S.）", text, "画外音那条也不能丢")

    def test_h_it_still_asks_to_judge_first(self):
        text = issues("新字段名：随便写点什么")[0]["text"]
        self.assertIn("先判断这一行是不是台词", text,
                      "顺序很重要：先判性质，再给改法")


if __name__ == "__main__":
    unittest.main()
