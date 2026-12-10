"""Opening-hook capability: opt-in structure check via the Failure contract.

    python3 -m unittest tests.test_hook_capability
"""

import tempfile
import unittest
from pathlib import Path

from end.hook import HOOK_TYPES, check_hook, hook_enabled
from end.stage_gates import check_stage

GOOD = (
    "# 第001集｜钩子\n\n## EP001-SC01｜内·卧室·日（0s - 10s）\n\n"
    "出场：女主\n钩子：悬念缺口：她婚礼当天收到一条只有地址的短信。\n\n女主：这是什么？\n"
)
NO_HOOK = (
    "# 第001集｜钩子\n\n## EP001-SC01｜内·卧室·日（0s - 10s）\n\n"
    "出场：女主\n\n女主：这是什么？\n"
)
LONG_FIRST = (
    "# 第001集｜钩子\n\n## EP001-SC01｜内·卧室·日（0s - 15s）\n\n"
    "出场：女主\n钩子：悬念缺口：一条只有地址的短信。\n\n女主：这是什么？\n"
)
BAD_TYPE = (
    "# 第001集｜钩子\n\n## EP001-SC01｜内·卧室·日（0s - 10s）\n\n"
    "出场：女主\n钩子：随便抓抓：一条短信。\n\n女主：这是什么？\n"
)


class HookCheckTest(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertFalse(hook_enabled({}))
        self.assertEqual(check_hook(NO_HOOK, {}), [])

    def test_enabled_good_hook_passes(self):
        self.assertEqual(check_hook(GOOD, {"hook_required": True}), [])

    def test_missing_hook_field_fails(self):
        fails = check_hook(NO_HOOK, {"hook_required": True})
        self.assertTrue(any(f.code == "EXT-HOOK-01" for f in fails))

    def test_first_scene_over_10s_fails(self):
        fails = check_hook(LONG_FIRST, {"hook_required": True})
        self.assertTrue(any("前 10 秒" in f.message for f in fails))

    def test_unknown_hook_type_fails(self):
        fails = check_hook(BAD_TYPE, {"hook_required": True})
        self.assertTrue(any("不在类型库" in f.message for f in fails))

    def test_type_library_nonempty(self):
        self.assertGreaterEqual(len(HOOK_TYPES), 6)


class HookGateIntegrationTest(unittest.TestCase):
    def _folder(self, script):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "_内部_").mkdir(parents=True)
        (folder / "_内部_" / "剧本.md").write_text(script, encoding="utf-8")
        return folder

    def test_legacy_locks_unaffected(self):
        ok, report = check_stage(self._folder(NO_HOOK), "script", {})
        self.assertTrue(ok, report)

    def test_hook_required_missing_hook_blocks_with_composed_brief(self):
        ok, report = check_stage(self._folder(NO_HOOK), "script", {"hook_required": True})
        self.assertFalse(ok)
        self.assertIn("EXT-HOOK-01", report)
        self.assertIn("负责：script", report)

    def test_hook_required_good_hook_passes(self):
        ok, report = check_stage(self._folder(GOOD), "script", {"hook_required": True})
        self.assertTrue(ok, report)


class StripHookDialogueTest(unittest.TestCase):
    """Hook metadata must never be spoken: strip it from feed 台词/画外音."""

    SCRIPT = (
        "# 第001集｜收纳\n\n## EP001-SC01｜内·厨房·日（0s - 8s）\n\n"
        "出场：年轻女性\n钩子：冲突前置：塞不进的杂物与即将溢出的秩序\n\n▲ 她塞杂物。\n"
    )
    FEED = (
        "台词:\n"
        "画外音：\"钩子：冲突前置：塞不进的杂物与即将溢出的秩序\"\n"
        "画外音：\"塞不进的杂物与即将溢出的秩序\"\n"
        "钩子说：\"冲突前置：塞不进的杂物与即将溢出的秩序\"\n"
        "年轻女性：\"真的塞不进去？\"\n"
        "音效 / BGM:\n塑料袋摩擦声\n"
    )

    def test_hook_lines_removed_real_dialogue_kept(self):
        from end.hook import strip_hook_dialogue

        cleaned = strip_hook_dialogue(self.FEED, self.SCRIPT)
        self.assertNotIn("钩子：冲突前置", cleaned)
        self.assertNotIn("钩子说", cleaned)
        self.assertIn("真的塞不进去", cleaned)
        self.assertIn("塑料袋摩擦声", cleaned)

    def test_no_hook_field_feed_untouched(self):
        from end.hook import strip_hook_dialogue

        self.assertEqual(strip_hook_dialogue(self.FEED, "# 无钩子\n"), self.FEED)

    def test_unquoted_hook_line_is_removed_too(self):
        """不带引号的「钩子：类型：一句抓点」也要删——实测 5af224c6b063 就是这一种。

        上一版只认 ``钩子："…"`` 那种带引号的行，于是 分镜.md 的 对白 栏被原样抄进
        封装稿台词栏，机检判 EXT-HOOK-02，三轮返修都在改别的格子。
        """
        from end.hook import strip_hook_dialogue

        feed = (
            "台词:\n"
            "钩子：悬念：深夜雨打竹窗，少女为何独坐?\n"
            "李清照：\"昨夜雨疏风骤\"\n"
            "音效 / BGM:\n细雨声\n"
        )
        cleaned = strip_hook_dialogue(feed, self.SCRIPT)   # SCRIPT 的钩子原文不同 → 靠说话人判
        self.assertNotIn("钩子：悬念", cleaned)
        self.assertIn("昨夜雨疏风骤", cleaned)
        self.assertIn("细雨声", cleaned)

    def test_plain_line_that_is_the_hook_text_is_removed(self):
        from end.hook import strip_hook_dialogue

        feed = (
            "台词:\n"
            "画外音：冲突前置：塞不进的杂物与即将溢出的秩序\n"
            "年轻女性：真的塞不进去？\n"
        )
        cleaned = strip_hook_dialogue(feed, self.SCRIPT)
        self.assertNotIn("塞不进的杂物", cleaned)
        self.assertIn("真的塞不进去", cleaned)

    def test_feed_instruction_forbids_hook_as_dialogue(self):
        from end.stage_runner import stage_instruction

        self.assertIn("钩子", stage_instruction("feed", {"model": "h3"}))
        self.assertIn("绝不能写进台词", stage_instruction("feed", {"model": "h3"}))


class HookBeatSemanticsTest(unittest.TestCase):
    """Hook must LAND in first 10s; a longer SC01 with an early beat is valid."""

    def _script(self, head, body):
        return "# 第001集｜钩子\n\n## EP001-SC01｜内·厨房·日（%s）\n\n出场：女主\n钩子：冲突前置：越塞越乱\n\n%s\n" % (head, body)

    def test_long_scene_with_early_beat_passes(self):
        s = self._script("0s - 12s", "▲ [0s-8s] 她塞杂物，越塞越乱。\n▲ [8s-12s] 她停手叹气。")
        self.assertEqual(check_hook(s, {"hook_required": True}), [])

    def test_beat_over_10s_fails(self):
        s = self._script("0s - 12s", "▲ [0s-12s] 她塞杂物。")
        fails = check_hook(s, {"hook_required": True})
        self.assertTrue(any("超出前 10 秒" in f.message for f in fails))

    def test_long_scene_without_beat_fails(self):
        s = self._script("0s - 12s", "▲ 她塞杂物。")
        fails = check_hook(s, {"hook_required": True})
        self.assertTrue(any("未标钩子 beat" in f.message for f in fails))


class HookCreateOptionTest(unittest.TestCase):
    """Hook is a create-time option, default off (scenery promos skip it)."""

    def setUp(self):
        import end.db as db
        from locks import blank_locks

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "hook.db"
        db._CONN = None
        db.DATA.mkdir()
        self.assertEqual(blank_locks()["hook_required"], False)

    def tearDown(self):
        import end.db as db

        db.DATA, db.DB_PATH, db._CONN = self._old

    def _create(self, params):
        import end.server as server
        from unittest.mock import patch

        with patch.object(server, "submit_agent_task", lambda task: True):
            # 立项必须带路线（P3 决策：多包端不传 → 400 ROUTE_PACK_REQUIRED）。
            # 本文件钉的是 hook 开关，与路线无关，这里只补前提。
            params = dict(params or {})
            params.setdefault("route_pack", "wan3-30")
            return server.rpc_create_project(params)

    def test_default_create_hook_off(self):
        from locks import read_locks
        import end.db as db

        project = self._create({"brief": "风景宣传片测试"})
        self.assertFalse(read_locks(db.project_dir(project["id"]))["hook_required"])

    def test_create_with_hook_option_on(self):
        from locks import read_locks
        import end.db as db

        project = self._create({"brief": "广告测试", "hook_required": True})
        self.assertTrue(read_locks(db.project_dir(project["id"]))["hook_required"])


if __name__ == "__main__":
    unittest.main()
