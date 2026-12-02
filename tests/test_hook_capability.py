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
