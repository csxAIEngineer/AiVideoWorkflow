"""fix/storyboard-dialogue-no-emotion: 情绪是剧本字段，不是分镜对白。

真实 bug（本机 b26ade63ae4a）：剧本「情绪：平静、展示基础状态」被 _DIALOGUE
正则当成台词提取（speaker=情绪），填进分镜对白栏 → 机检「对白字段写成了情绪
描述」反复报错。修复：_SKIP_DIALOGUE 排除情绪等剧本字段；restore 始终用剧本
台词或「无」覆盖对白栏（程序锁定槽，确定性清理模型污染）。
"""

import unittest

from Agents.workers.storyboard_skeleton import restore_storyboard_locks, storyboard_skeleton
from end.gates import dialogue_emotion_shots

SCRIPT = """# 第001集

## EP001-SC01｜外·草地·日（0s - 25s）

出场：丸子头女孩

▲ 女孩自然站立侧面。

情绪：平静、展示基础状态

## EP001-SC02｜外·草地·日（25s - 55s）

出场：丸子头女孩

▲ 女孩演示圆肩驼背。

女孩（低声）：不能再凑合了。

情绪：紧张、失衡警示
"""


class DialogueNoEmotionTest(unittest.TestCase):
    def test_emotion_not_extracted_as_dialogue(self):
        sk = storyboard_skeleton({"script": SCRIPT})
        for shot in sk["shots"]:
            self.assertNotIn("情绪", shot.get("dialogue") or "")
        # 真实台词仍提取
        joined = " ".join(sh.get("dialogue") or "" for sh in sk["shots"])
        self.assertIn("不能再凑合了", joined)

    def test_restore_clears_emotion_pollution(self):
        sk = storyboard_skeleton({"script": SCRIPT})
        board = "\n\n".join(
            "## %s\n时长：%s\n资产：图1\n对白：情绪：平静、展示基础状态\n" % (sh["id"], sh["duration"])
            for sh in sk["shots"]
        )
        self.assertTrue(dialogue_emotion_shots(board))  # 污染存在
        restored = restore_storyboard_locks(board, sk)
        self.assertEqual(dialogue_emotion_shots(restored), [])  # 清掉

    def test_restore_keeps_real_dialogue(self):
        sk = storyboard_skeleton({"script": SCRIPT})
        board = "\n\n".join(
            "## %s\n时长：%s\n资产：图1\n对白：无\n" % (sh["id"], sh["duration"])
            for sh in sk["shots"]
        )
        restored = restore_storyboard_locks(board, sk)
        self.assertIn("不能再凑合了", restored)  # 剧本台词回写


if __name__ == "__main__":
    unittest.main()
