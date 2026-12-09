"""机检与简报必须按同一个路线上限判稿（实测项目 fc88537177c8 白跑 3 轮返修）。

`end/stage_gates.py` 给 `shot_skeleton_failures` 构造 state 时漏了 `locks`，
于是 `packing_shot_skeleton` 落 `clip_limit(locks=None)=30`：happywan-45 的 45 秒片
（7 镜 = 7+7+7+6+6+6+6，正好装进单段上限 45）被判成"必须 2 段"，而简报那条路径
带着 locks 算出的是 1 段。模型三轮都老老实实写 1 段（它是对的），机检三轮都不过。
"""

import ast
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents.workers.feed import shot_skeleton_failures  # noqa: E402

# 真实数据（fc88537177c8）：7 镜合计 45 秒，route=happywan-45（单段上限 45）
SHOTS = [{"id": "S0%d" % i, "duration": d} for i, d in enumerate([7, 7, 7, 6, 6, 6, 6], start=1)]
LOCKS = {"model": "h3", "route": "happywan-45", "duration_seconds": 45, "track": "1"}
FEED = """## 【封装单元 1/1】
duration: 45
总体描述:
测试
参考素材引用:
无
分镜:
分镜1（00:00.000-00:07.000）：画面一
分镜2（00:07.000-00:14.000）：画面二
分镜3（00:14.000-00:21.000）：画面三
分镜4（00:21.000-00:27.000）：画面四
分镜5（00:27.000-00:33.000）：画面五
分镜6（00:33.000-00:39.000）：画面六
分镜7（00:39.000-00:45.000）：画面七
台词:
无台词
音效 / BGM:
环境声
风格 / 情绪:
画面风格：测试画风
负向清单:
不要字幕、不要水印、不要复杂文字
"""


class GateLocksTest(unittest.TestCase):
    def _state(self, with_locks):
        state = {"storyboard": "", "shots": SHOTS, "source": ""}
        if with_locks:
            state["locks"] = LOCKS
        return state

    def test_a_the_real_draft_passes_when_locks_are_passed(self):
        errors = shot_skeleton_failures(FEED, self._state(True))
        self.assertEqual([], errors, "45 秒装进上限 45 的单段稿必须通过：%s" % errors[:2])

    def test_b_missing_locks_is_exactly_the_old_bug(self):
        """不带 locks 时旧行为会要求 2 段——这条钉住"为什么会白跑三轮"。"""
        errors = shot_skeleton_failures(FEED, self._state(False))
        joined = "\n".join(errors)
        self.assertTrue(errors, "漏传 locks 的旧路径必须仍然暴露问题（不是被放宽）")
        self.assertIn("已采纳的划分是 2 段", joined, joined[:200])

    def test_c_stage_gates_state_carries_locks(self):
        """源码守卫：`stage_gates` 构造给机检的 state 必须含 `locks`。

        这条比行为测试更早失败，且不会因 fixture 与真实分镜脱钩而假绿。
        """
        path = os.path.join(REPO, "end", "stage_gates.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        found = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "shot_skeleton_failures"
                    and len(node.args) >= 2 and isinstance(node.args[1], ast.Dict)):
                keys = [k.value for k in node.args[1].keys if isinstance(k, ast.Constant)]
                found.append(keys)
        self.assertTrue(found, "没找到 shot_skeleton_failures 的 dict state 构造")
        for keys in found:
            self.assertIn("locks", keys,
                          "机检 state 少了 locks → clip_limit 落默认 30，会按错的路线判稿")


if __name__ == "__main__":
    unittest.main()
