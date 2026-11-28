"""对白被压缩机检按台词本体匹配，容忍说话人格式差异。

真实活项目卡死：分镜「对白：女生：不能再凑合了。」在封装写成
「女生说："不能再凑合了。"」（加「说」/引号），精确子串匹配误判压缩→修补 3 次卡死。
修复后按本体匹配；真缺对白仍 FAIL。
"""

import unittest

from end.stages.feed_format import _spoken_utterance, feed_duration_failures


def _feed(dialogue):
    return "## 【封装单元 1/1】\nduration: 8\n台词:\n%s\n音效 / BGM:\n雨声。\n" % dialogue


def _board(spoken):
    return "## 段 1\n对白：%s\n" % spoken


def _compression_errors(feed, board):
    errors = feed_duration_failures(feed, storyboard=board, shots=[], limit=30, locks={"model": "h3"})
    return [e for e in errors if "对白被压缩" in e]


class DialogueCoverageFormatTest(unittest.TestCase):
    def test_speaker_verb_and_quotes_tolerated(self):
        board = _board("女生：不能再凑合了。")
        feed = _feed('女生说："不能再凑合了。"')
        self.assertEqual(_compression_errors(feed, board), [])

    def test_exact_match_still_passes(self):
        board = _board("女生：不能再凑合了。")
        feed = _feed("女生：不能再凑合了。")
        self.assertEqual(_compression_errors(feed, board), [])

    def test_genuinely_missing_dialogue_fails(self):
        board = _board("女生：不能再凑合了。")
        feed = _feed('女生说："今天天气不错。"')
        errors = _compression_errors(feed, board)
        self.assertEqual(len(errors), 1)
        self.assertIn("不能再凑合了", errors[0])

    def test_vo_annotation_tolerated(self):
        board = _board("林遥（VO）：生活可以随性，但我的皮肤不能再盲目将就了。")
        feed = _feed('林遥（VO）说："生活可以随性，但我的皮肤不能再盲目将就了。"')
        self.assertEqual(_compression_errors(feed, board), [])

    def test_narration_tolerated(self):
        board = _board("旁白：她终于学会了拒绝。")
        feed = _feed('旁白："她终于学会了拒绝。"')
        self.assertEqual(_compression_errors(feed, board), [])

    def test_escaped_quotes_tolerated(self):
        board = _board("女生：不能再凑合了。")
        feed = _feed('女生说：\\"不能再凑合了。\\"')
        self.assertEqual(_compression_errors(feed, board), [])

    def test_utterance_helper(self):
        self.assertEqual(_spoken_utterance("女生：不能再凑合了。"), "不能再凑合了。")
        self.assertEqual(_spoken_utterance("林遥（VO）：生活可以随性。"), "生活可以随性。")
        self.assertEqual(_spoken_utterance("不能再凑合了。"), "不能再凑合了。")

    def test_empty_marker_not_treated_as_dialogue(self):
        # 「旁白：无」是空标记，不是要保留的台词（真实项目曾因此误判缺少「无」）。
        board = "## 段 1\n对白：女生：不能再凑合了。\n旁白：无\n"
        feed = _feed('女生说："不能再凑合了。"')
        self.assertEqual(_compression_errors(feed, board), [])


class RealIncident823e80c34eb9Test(unittest.TestCase):
    """真实事故回归（活项目 823e80c34eb9，2026-11-28）。

    分镜「对白：女生：不能再凑合了。」在封装稿写成「女生说："不能再凑合了。"」，
    旧精确子串机检误判「对白被压缩」→ 自动修补 3 次仍卡死。原始行内嵌于此，
    即使 CI 无 data/ 也永久回归。来源：data/web_projects/823e80c34eb9/_内部_/
    分镜.md:46 与 feed.md:52。
    """

    # 分镜.md 真实对白/旁白行（节选含该句的单元）。
    REAL_BOARD = "\n".join((
        "## 段 5",
        "对白：女生：不能再凑合了。",
        "旁白：无",
        "## 段 6",
        "对白：女生：普通生活可以随性，但状态不能将就。",
        "旁白：无",
    ))
    # feed.md 真实台词渲染（说话人加「说」+引号）。
    REAL_FEED = "\n".join((
        "## 【封装单元 2/3】",
        "duration: 20",
        "台词:",
        '女生说："不能再凑合了。"',
        '女生说："普通生活可以随性，但状态不能将就。"',
        "音效 / BGM:",
        "环境底噪。",
    ))

    def test_real_lines_not_flagged_as_compressed(self):
        self.assertEqual(_compression_errors(self.REAL_FEED, self.REAL_BOARD), [])

    def test_real_line_genuinely_dropped_still_fails(self):
        feed = self.REAL_FEED.replace('女生说："不能再凑合了。"\n', "")
        errors = _compression_errors(feed, self.REAL_BOARD)
        self.assertTrue(any("不能再凑合了" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
