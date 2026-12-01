"""#4 residual：无前缀纯情绪词列表也要拦（对白：压抑、冷峻、审视）。

上一轮 dialogue_emotion_shots 只拦「情绪：…」带前缀的污染；本测试钉住补齐后的
保守启发式：无说话人、无引号、无句子标点、顿号/逗号分隔的 ≥2 个不同短情绪形容词
才拦。大量正常对白与名词/动词列表边界用例必须放行（严格避免误伤）。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end.gates import dialogue_emotion_claim, dialogue_emotion_shots
from end.stage_gates import check_stage

ROOT = Path(__file__).resolve().parents[1]
# 冻结污染样本目录（real-flow 产物会被 harness 重跑覆盖，不再含污染）。
REAL = ROOT / "tests" / "fixtures" / "realflow_polluted"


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


# 真实样本 script.md 的情绪行（去掉「情绪：」前缀后就是残留污染形态）。
REAL_EMOTION_LISTS = (
    "压抑、冷峻、审视",
    "虚伪热闹、紧张、隐忍",
    "庄严、突发、惊恐",
    "震惊、掌控、恐惧反转",
)


class UnprefixedEmotionListTest(unittest.TestCase):
    def test_real_sample_emotion_lists_unprefixed_are_flagged(self):
        for value in REAL_EMOTION_LISTS:
            self.assertEqual(
                dialogue_emotion_shots(_shot("S01", value)), [("S01", value)], value
            )

    def test_comma_variants_are_flagged(self):
        for value in ("压抑，冷峻", "压抑,冷峻", "焦虑、恐惧、愤怒、悲伤"):
            self.assertEqual(len(dialogue_emotion_shots(_shot("S01", value))), 1, value)

    def test_unseen_emotion_words_via_state_morpheme_are_flagged(self):
        # 不在词表、但含情绪语素的形容词列表也要拦。
        for value in ("怅惘、落寞", "惶恐、不安", "忧郁、焦灼", "紧张、松弛"):
            self.assertEqual(len(dialogue_emotion_shots(_shot("S01", value))), 1, value)

    def test_spaces_and_trailing_separator_are_flagged(self):
        for value in (" 压抑 、 冷峻 ", "压抑、冷峻、"):
            self.assertEqual(len(dialogue_emotion_shots(_shot("S01", value))), 1, value)

    def test_claim_lists_shot_and_guidance(self):
        claim = dialogue_emotion_claim(_shot("S03", "压抑、冷峻、审视"))
        self.assertIn("S03", claim)
        self.assertIn("压抑、冷峻、审视", claim)
        self.assertIn("对白：无", claim)

    def test_only_polluted_shots_are_listed(self):
        text = "\n\n".join(
            (
                _shot("S01", "压抑、冷峻、审视"),
                _shot("S02", "无"),
                _shot("S05", "虚伪热闹、紧张、隐忍"),
                _shot("S06", "堂哥：弟妹啊，这杯酒不喝。"),
            )
        )
        self.assertEqual(
            [shot for shot, _v in dialogue_emotion_shots(text)], ["S01", "S05"]
        )


class LegalDialogueNotFlaggedTest(unittest.TestCase):
    """严格避免误伤：正常对白一律放行。"""

    def test_speaker_dialogue_is_legal(self):
        for value in (
            "无",
            "顾母（O.S.）：这婚，撑不过三天。",
            "堂哥：弟妹啊，这杯酒不喝，可就是看不起我。",
            "沈棠（低声，温柔却坚定）：别碰他。老公累了，我替他喝。",
            "甲：好。",
            "顾深说：我没事。",
            "顾深说我没事",
            "律师：根据婚前特别授权协议，顾氏全部遗产由合法妻子沈棠继承。即刻生效。",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_emotion_annotation_and_emotion_named_speaker_are_legal(self):
        for value in (
            "顾深（情绪：压抑）：我没事。",
            "情绪专家：你好。",
            "情绪专家（冷静）：我们来谈谈。",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_complete_sentences_are_legal(self):
        for value in (
            "走吧。",
            "我们回家吧。",
            "这婚，撑不过三天。",
            "别碰他！",
            "老公累了，我替他喝。",
            "好，好，好。",
            "压抑、冷峻。",
            "压抑、冷峻！",
            "压抑？冷峻？",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_repetition_and_interjection_are_legal(self):
        for value in ("好、好、好", "哈哈、嘿嘿", "嗯、哦", "走、走"):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_plain_noun_verb_lists_are_legal(self):
        for value in (
            "苹果、香蕉",
            "桌子、椅子",
            "吃饭、睡觉",
            "今天、明天",
            "红色、蓝色",
            "走路、跑步",
            "手机、电脑",
            "北京、上海",
            "男人、女人",
            "白天、黑夜",
            "高山、流水",
            "春风、秋雨",
            "苹果、香蕉、橘子",
            "第一、第二",
            "U1、U2",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_morpheme_bearing_verbs_nouns_are_legal(self):
        # 含情绪语素但本身是动词/名词，词级排除放行。
        for value in (
            "沉思、阴影",
            "凝固、凝结",
            "独立、执行",
            "森林、木头",
            "威胁、权威",
            "黑暗、暗示",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_single_word_is_not_a_list(self):
        for value in ("压抑", "冷峻", "无", "温柔"):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_quotes_brackets_and_long_phrases_are_legal(self):
        for value in (
            "「压抑、冷峻」",
            "“压抑、冷峻”",
            "压抑、冷峻（内心）",
            "压抑的感觉、冷峻的态度",
        ):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_mixed_emotion_and_non_emotion_is_legal(self):
        for value in ("压抑、苹果", "压抑、吃饭", "紧张、会议"):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_subject_bearing_phrases_are_legal(self):
        for value in ("我压抑、我冷峻", "他愤怒、她悲伤", "顾深说、沈棠听"):
            self.assertEqual(dialogue_emotion_shots(_shot("S01", value)), [], value)

    def test_emotion_state_words_bare_list_is_pollution(self):
        # 安静/平静 本身就是情绪状态词，裸列表（无说话人）属于污染，应拦。
        self.assertEqual(len(dialogue_emotion_shots(_shot("S01", "安静、平静"))), 1)


class StructurePreservedTest(unittest.TestCase):
    def test_first_dialogue_line_wins_like_project_shots(self):
        text = _shot("S01", "甲：好。") + "\n对白：压抑、冷峻"
        self.assertEqual(dialogue_emotion_shots(text), [])

    def test_prose_without_shot_headings_is_not_checked(self):
        self.assertEqual(dialogue_emotion_shots("对白：压抑、冷峻"), [])
        self.assertEqual(dialogue_emotion_shots(""), [])

    def test_prefix_case_still_flagged(self):
        self.assertEqual(
            dialogue_emotion_shots(_shot("S01", "情绪：压抑、冷峻、审视")),
            [("S01", "情绪：压抑、冷峻、审视")],
        )


class StoryboardGateUnprefixedTest(unittest.TestCase):
    def test_gate_fails_on_unprefixed_emotion_list(self):
        folder = _board_folder(_shot("S01", "压抑、冷峻、审视"))
        ok, report = check_stage(folder, "storyboard", {"material_mode": "M1"})
        self.assertFalse(ok)
        self.assertIn("S01", report)
        self.assertIn("压抑", report)

    def test_gate_passes_on_clean_dialogue(self):
        board = "\n\n".join(
            (
                _shot("S01", "无"),
                _shot("S02", "顾母（O.S.）：这婚，撑不过三天。"),
                _shot("S03", "苹果、香蕉"),
            )
        )
        folder = _board_folder(board)
        with patch(
            "Agents.workers.storyboard_skeleton.storyboard_skeleton_failures",
            return_value=[],
        ):
            ok, report = check_stage(folder, "storyboard", {"material_mode": "M1"})
        self.assertTrue(ok, report)

    def test_real_sample_pollution_still_caught(self):
        path = REAL / "storyboard.md"
        if not path.is_file():
            self.skipTest("real-flow sample not present")
        text = path.read_text(encoding="utf-8")
        shots = [shot for shot, _v in dialogue_emotion_shots(text)]
        self.assertIn("S01", shots)
        self.assertIn("S05", shots)
        self.assertGreaterEqual(len(shots), 3)


if __name__ == "__main__":
    unittest.main()
