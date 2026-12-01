"""#4 storyboard dialogue pollution: script 情绪 lines must not land in 对白.

Real sample 93874d8761e6 wrote 「对白：情绪：压抑、冷峻、审视」 on S01/S05/S08.
The gate flags the clear violation (value starts with 情绪：) and leaves legal
dialogue (无 / 说话人（神态）：台词) alone.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end.gates import dialogue_emotion_claim, dialogue_emotion_shots
from end.stage_gates import check_stage

ROOT = Path(__file__).resolve().parents[1]
# 冻结污染样本（real-flow 产物会被 harness 重跑覆盖，不再含污染）。
REAL = ROOT / "tests" / "fixtures" / "realflow_polluted" / "storyboard.md"


def _shot(shot_id, dialogue, action="她推门进来。"):
    return "\n".join(
        (
            "## %s" % shot_id,
            "动作：%s" % action,
            "景别机位：中景，平视",
            "时长：6",
            "资产：图1",
            "对白：%s" % dialogue,
            "旁白：无",
        )
    )


def _board_folder(board):
    folder = Path(tempfile.mkdtemp())
    internal = folder / "_内部_"
    internal.mkdir()
    (internal / "分镜.md").write_text(board, encoding="utf-8")
    (folder / "spec.json").write_text(
        json.dumps({"assets": [{"id": "图1", "title": "门"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return folder


class DialogueEmotionHelperTest(unittest.TestCase):
    def test_emotion_line_in_dialogue_is_flagged(self):
        text = _shot("S01", "情绪：压抑、冷峻、审视")
        self.assertEqual(
            dialogue_emotion_shots(text), [("S01", "情绪：压抑、冷峻、审视")]
        )
        claim = dialogue_emotion_claim(text)
        self.assertIn("S01", claim)
        self.assertIn("情绪", claim)
        self.assertIn("对白：无", claim)

    def test_halfwidth_colon_and_spaces_are_flagged(self):
        self.assertEqual(len(dialogue_emotion_shots(_shot("S01", "情绪: 虚伪热闹"))), 1)
        self.assertEqual(len(dialogue_emotion_shots(_shot("S01", "情绪 ：压抑"))), 1)

    def test_legal_dialogue_is_not_flagged(self):
        for value in (
            "无",
            "顾母（O.S.）：这婚，撑不过三天。",
            "堂哥：弟妹啊，这杯酒不喝，可就是看不起我。",
            "沈棠（低声，温柔却坚定）：别碰他。老公累了，我替他喝。",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)
        self.assertEqual(dialogue_emotion_claim(_shot("S01", "无")), "")

    def test_speaker_annotated_with_emotion_stays_legal(self):
        self.assertEqual(
            dialogue_emotion_shots(_shot("S01", "顾深（情绪：压抑）：我没事。")), []
        )
        self.assertEqual(dialogue_emotion_shots(_shot("S01", "情绪专家：你好。")), [])

    def test_only_polluted_shots_are_listed(self):
        text = "\n\n".join(
            (
                _shot("S01", "情绪：压抑、冷峻、审视"),
                _shot("S02", "无"),
                _shot("S05", "情绪：虚伪热闹、紧张、隐忍"),
            )
        )
        self.assertEqual(
            [shot for shot, _value in dialogue_emotion_shots(text)], ["S01", "S05"]
        )

    def test_first_dialogue_line_wins_like_project_shots(self):
        text = _shot("S01", "甲：好。") + "\n对白：情绪：压抑"
        self.assertEqual(dialogue_emotion_shots(text), [])

    def test_prose_without_shot_headings_is_not_checked(self):
        self.assertEqual(dialogue_emotion_shots("对白：情绪：压抑"), [])
        self.assertEqual(dialogue_emotion_shots(""), [])


class StoryboardGatePollutionTest(unittest.TestCase):
    def test_gate_fails_on_emotion_dialogue(self):
        folder = _board_folder(_shot("S01", "情绪：压抑、冷峻、审视"))
        ok, report = check_stage(folder, "storyboard", {"material_mode": "M1"})
        self.assertFalse(ok)
        self.assertIn("S01", report)
        self.assertIn("情绪", report)

    def test_gate_passes_on_clean_dialogue(self):
        board = "\n\n".join(
            (
                _shot("S01", "无"),
                _shot("S02", "顾母（O.S.）：这婚，撑不过三天。"),
            )
        )
        folder = _board_folder(board)
        with patch(
            "Agents.workers.storyboard_skeleton.storyboard_skeleton_failures",
            return_value=[],
        ):
            ok, report = check_stage(folder, "storyboard", {"material_mode": "M1"})
        self.assertTrue(ok, report)

    def test_real_sample_pollution_is_caught(self):
        if not REAL.is_file():
            self.skipTest("real-flow sample not present")
        text = REAL.read_text(encoding="utf-8")
        shots = [shot for shot, _value in dialogue_emotion_shots(text)]
        self.assertIn("S01", shots)
        self.assertIn("S05", shots)
        self.assertGreaterEqual(len(shots), 3)


if __name__ == "__main__":
    unittest.main()
