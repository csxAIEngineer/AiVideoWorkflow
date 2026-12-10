"""无画面镜头（黑场 / 纯声音）允许资产为空——解开简报与机检互相矛盾的死结。

实测项目 `3ff5a307a2c2` 的 S07（景别机位「黑场 / 无」，16 秒纯声音尾声）资产栏留空，
被判「分镜未完成：S07 缺资产」，**3 轮自动返修都改不过**。

根因不是模型能力，是**规格自相矛盾**：

```
简报（debug/trace/0004）：这一镜的人物或场景对不上对照表时，资产字段留空，不要改用别的资产。
机检（storyboard_contract._assets）：资产栏为空 → 缺资产 → 拦住
```

模型照简报做了却被拦，而且没有合法走法：填资产 = 简报明令禁止的「改用别的资产」；
留空 = 机检 FAIL。

本文件钉三件事：
- 无画面镜头留空**放行**（这是唯一正确的写法）
- 有画面但资产空**仍然拦**——一致性锁不能被顺带拆掉
- 拦的时候文案必须说清「不是忘了填」，否则模型会去随便挂一个资产（正是简报禁止的）
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import storyboard_contract as sc  # noqa: E402

KNOWN = ["图1", "图2"]


def board(*rows):
    return "\n\n".join(rows)


def shot(shot_id, action, camera, duration, assets):
    return "## %s\n动作：%s\n景别机位：%s\n时长：%s\n资产：%s" % (
        shot_id, action, camera, duration, assets)


class PicturelessShotsTest(unittest.TestCase):
    def test_a_black_screen_shot_passes_with_empty_assets(self):
        text = board(shot("S01", "林萧推门。", "中景 / 平视", 4, "图1"),
                     shot("S07", "黑场，风声渐弱。", "黑场 / 无", 16, ""))
        shots, report = sc.project_shots(text, KNOWN)
        self.assertEqual("", report, "黑场镜头留空是唯一正确的写法，不该再拦：%s" % report)
        self.assertEqual(2, len(shots))
        self.assertEqual([], [s["images"] for s in shots if s["id"] == "S07"][0])

    def test_b_a_shot_with_picture_still_needs_assets(self):
        """放宽只给无画面镜头。有画面的仍然要挂——否则一致性锁就被顺带拆了。"""
        text = board(shot("S01", "林萧推门。", "中景 / 平视", 4, "图1"),
                     shot("S02", "一只陌生的巨兽从雾里走出来。", "全景 / 仰拍", 5, ""))
        _shots, report = sc.project_shots(text, KNOWN)
        self.assertIn("S02 缺资产", report)

    def test_c_the_block_message_says_it_is_not_a_forgotten_field(self):
        text = board(shot("S02", "一只陌生的巨兽从雾里走出来。", "全景 / 仰拍", 5, ""))
        _shots, report = sc.project_shots(text, KNOWN)
        self.assertIn("图册里没有它要的素材", report)
        self.assertIn("不要为了过机检随便挂一个资产", report,
                      "不写这句，模型会以为漏了字段、随便挂一个资产去过关——正是简报禁止的")
        self.assertIn("回 P2 补资产", report, "必须给出两条真路：补资产 或 改写这一镜")

    def test_d_only_the_camera_field_decides(self):
        """只认景别机位里的黑场词：动作里写「黑场」不算，裸「无」也不算。"""
        self.assertTrue(sc.is_pictureless({"景别机位": "黑场 / 无"}))
        self.assertTrue(sc.is_pictureless({"景别机位": "黑屏"}))
        self.assertFalse(sc.is_pictureless({"景别机位": "远景 / 无"}),
                         "「无」可能是「无运镜」，有画面的不能混进来")
        self.assertFalse(sc.is_pictureless({"景别机位": "中景 / 平视", "动作": "黑场过渡"}),
                         "动作里提黑场不算声明无画面")

    def test_e_the_real_project_is_unblocked(self):
        folder = os.path.join(REPO, "data", "web_projects", "3ff5a307a2c2", "_内部_")
        if not os.path.isdir(folder):
            self.skipTest("实测项目不在盘上")
        with open(os.path.join(folder, "分镜.md"), encoding="utf-8") as handle:
            text = handle.read()
        shots, report = sc.project_shots(text, ["图1", "图2", "图3", "图4", "图5", "图6"])
        self.assertEqual("", report, "这个项目的死结必须解开：%s" % report)
        self.assertEqual(7, len(shots))

    def test_f_unknown_ids_are_still_rejected(self):
        """顺带确认：改这一格没有放松「资产不在对照表」那条。"""
        text = board(shot("S01", "林萧推门。", "中景 / 平视", 4, "图9"))
        _shots, report = sc.project_shots(text, KNOWN)
        self.assertIn("资产不在对照表", report)


if __name__ == "__main__":
    unittest.main()
