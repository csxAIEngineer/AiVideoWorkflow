"""「画外音未登记」保持**诊断**，不升级成 FAIL——这是一条决定，不是一个遗留。

升级会直接把 P3.5 的 F1 振荡装回来，机制是死的：

    机检要求「说话人 ∈ 出场」  ←→  语义审查要求「出场里不许有没出场的角色」

画外音**本来就不出画面**，所以它天然满足"该在场"、天然满足"不该进出场名单"。
一旦把「画外音未登记」判成 FAIL，模型唯一的出路就是把它登记进出场；
而登记之后语义审查就会报 `[阻断] 幽灵角色` 要求删掉——删掉又撞回机检。
这正是项目 e2dd8f5027f8 实测到的 V2→V3 振荡（V2 已过机检，是审查把它推回失败的）。

所以严格口径**保留为显式开关**（`strict_offscreen=True`），由调用方自己承担这个后果；
默认口径必须是不阻断。本文件把两件事都钉住：默认不阻断、开关真的能阻断（不是死代码）。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents.workers.script_skeleton import (  # noqa: E402
    KIND_OFFSCREEN_UNREGISTERED,
    KIND_ONSCREEN_ABSENT,
    scene_speaker_cast_issues,
    script_skeleton_failures,
)

SCENE_OFFSCREEN = {"id": "EP001-SC01", "heading": "EP001-SC01｜内·弄堂·夜",
                   "cast": "巨型水果群、木箱障碍", "body": "主角（O.S.）：稳住！"}
SCENE_REGISTERED = {"id": "EP001-SC01", "heading": "EP001-SC01｜内·弄堂·夜",
                    "cast": "主角（画外音）、巨型水果群", "body": "主角（O.S.）：稳住！"}
SCENE_ONSCREEN = {"id": "EP001-SC01", "heading": "EP001-SC01｜内·弄堂·夜",
                  "cast": "巨型水果群", "body": "女主：你写了一夜。"}


class OffscreenPolicyTest(unittest.TestCase):
    def test_a_unregistered_offscreen_is_diagnostic_by_default(self):
        issues = scene_speaker_cast_issues(SCENE_OFFSCREEN)
        kinds = {item["kind"] for item in issues}
        self.assertIn(KIND_OFFSCREEN_UNREGISTERED, kinds,
                      "要能报出来——不报就没人知道这一号没登记：%s" % issues)
        self.assertFalse([i for i in issues if i["blocking"]],
                         "默认必须不阻断：阻断会把 F1 的 ping-pong 装回来（见模块 docstring）")

    def test_b_the_strict_switch_actually_works_and_is_not_dead_code(self):
        strict = scene_speaker_cast_issues(SCENE_OFFSCREEN, strict_offscreen=True)
        self.assertTrue([i for i in strict if i["blocking"]],
                        "开关必须真的能升级为阻断，否则它就是骗人的死参数")

    def test_c_the_gate_does_not_fail_on_the_diagnostic(self):
        """端到端：默认口径下这条诊断**不该**出现在机检 FAIL 里。"""
        text = ("# 第001集｜测试\n\n## EP001-SC01｜内·弄堂·夜（0s - 45s）\n\n"
                "出场：巨型水果群、木箱障碍\n情绪：紧张\n\n"
                "▲ 镜头推近。\n\n主角（O.S.）：稳住！\n")
        skeleton = {"shots": [], "duration_lock": ""}
        self.assertEqual([], script_skeleton_failures(text, skeleton))

    def test_d_onscreen_absent_is_still_blocking(self):
        """A 案没放宽的那一条：出声说话人不在出场名单，必须仍然阻断。"""
        issues = scene_speaker_cast_issues(SCENE_ONSCREEN)
        blocked = [i for i in issues if i["blocking"]]
        self.assertEqual([KIND_ONSCREEN_ABSENT], [i["kind"] for i in blocked], issues)

    def test_e_registered_offscreen_produces_no_complaint(self):
        self.assertEqual([], scene_speaker_cast_issues(SCENE_REGISTERED),
                         "登记画外音是合法写法，不许反过来判它（登记了也算违规 = 两侧永远对不上）")


if __name__ == "__main__":
    unittest.main()
