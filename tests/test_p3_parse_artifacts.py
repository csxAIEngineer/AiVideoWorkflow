"""机检误报的三条源头：时间码 beat 行被当成对白 / 钩子类型吞了 beat 前缀 / `≤` 不认。

实测项目 `813f56c83fe6`（武侠打斗）被这些误报连烧 **3 轮自动返修**：

```
[script] SCRIPT-STRUCT：对白出声说话人「00」未出现在 EP001-SC01 的出场名单里
[script] EXT-HOOK-01：首场时长 45.0 秒且未标钩子 beat
[script] EXT-HOOK-01：钩子类型「[0s-≤10s] 视觉奇观」不在类型库
```

三条其实是**同一个根因的两面**：beat 行用时间码写、`_SPEAKER_LINE` 把冒号当"说话人："，
而 `_BEAT_RANGE` 只认纯数字上界、`≤` 一出现就当"没标 beat"。
误报比漏报更贵：漏报只是少拦一次，误报会让模型**反复改一个不存在的问题**，每轮都计费。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents.workers.script_skeleton import (  # noqa: E402
    _TIMECODE_HEAD,
    scene_speaker_cast_issues,
)
from end.hook import (  # noqa: E402
    HOOK_TYPES,
    _BEAT_RANGE,
    check_hook,
    hook_enabled,
)

BEAT_LINES = [
    "00:00 - 00:05 [静]",
    "0:12 - 0:25（升级）",
    "00:00-00:10 钩子",
    "0:00~0:10｜开场",
    "00:25 – 00:38 [决胜]",
]
REAL_SPEAKERS = ["主角：稳住！", "007：我是人名不是时间", "他：12:30 - 13:00 见", "阿香（O.S.）：来了"]


class TimecodeNotSpeakerTest(unittest.TestCase):
    def test_a_beat_lines_are_not_dialogue(self):
        for line in BEAT_LINES:
            self.assertTrue(_TIMECODE_HEAD.match(line), "时间码行没被认出来：%s" % line)

    def test_b_real_speaker_lines_still_count(self):
        for line in REAL_SPEAKERS:
            self.assertFalse(_TIMECODE_HEAD.match(line), "真人台词被误杀：%s" % line)

    def test_c_the_real_script_produces_no_phantom_speaker(self):
        body = "\n".join(BEAT_LINES + ["主角：稳住！", "女主：来了。"])
        scene = {"id": "EP001-SC01", "heading": "EP001-SC01", "cast": "巨型水果群", "body": body}
        names = [item["name"] for item in scene_speaker_cast_issues(scene)]
        self.assertNotIn("00", names, "「说话人 00」这条误报必须绝迹：%s" % names)
        self.assertNotIn("0", names, "「说话人 0」同理（半截时间码）：%s" % names)
        self.assertEqual(["主角", "女主"], sorted(set(names)), "真说话人一个都不能少")


class HookBeatParseTest(unittest.TestCase):
    def test_d_beat_range_accepts_the_less_than_prefix(self):
        # 过去只认 [0s-10s]：`≤` 一出现就判"没标 beat"，于是"未标钩子 beat"误报落地
        for text in ("[0s-≤10s]", "[0s-10s]", "[0–10s]", "[0s~10s]", "[0s 至 10s]"):
            self.assertTrue(_BEAT_RANGE.search(text), "beat 区间认不出：%s" % text)

    def _script(self, hook_line):
        return ("## EP001-SC01｜内·山寺藏经阁（0s - 45s）\n\n出场：巨型水果群\n\n%s\n" % hook_line)

    def test_e_the_bracket_prefix_is_not_the_hook_type(self):
        # 注意 `hook_required`：`check_hook` 第一行就是 `hook_enabled(locks)`，
        # 锁没开则整条门直接返回 []，测试会**空过**（vacuous green）。
        # 我先就踩过这个：test_f 空结果不是"放宽成功"，是根本没跑。
        self.assertTrue(hook_enabled({"hook_required": True}), "开关本身要有效")
        self.assertIn("视觉奇观", HOOK_TYPES, "类型库本身要有这一项（否则下面的断言没意义）")
        codes = [f.code for f in check_hook(
            self._script("钩子：[0s-≤10s] 视觉奇观：雨夜山寺，流星雨砸在发光网格上"),
            {"model": "h3", "route": "happywan-45", "hook_required": True})]
        self.assertNotIn("EXT-HOOK-01", codes,
                         "带 beat 前缀的钩子行不许再报『类型不在库』/『未标 beat』：%s" % codes)

    def test_f_a_real_wrong_type_is_still_caught(self):
        codes = [f.code for f in check_hook(self._script("钩子：炸裂开场：一句抓点"),
                                           {"model": "h3", "route": "happywan-45",
                                            "hook_required": True})]
        self.assertIn("EXT-HOOK-01", codes, "真写错的类型不许因为这次放宽跟着漏掉")


if __name__ == "__main__":
    unittest.main()
