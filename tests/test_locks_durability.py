"""AL-6: locks.json / run_state.json durability and lock-answer serialization.

A crash mid-write must not truncate user locks; a corrupt file must be
quarantined and reported, never silently reset; answer_lock / run_lock_turn
must hold the project lock across their read-modify-write of locks.json.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
import locks as canonical_locks
from end.db import project_dir, write_project
from end.render_loop import empty_state, load_run_state, project_lock
from end.server import answer_lock, run_lock_turn
from locks import blank_locks, read_locks, write_locks
from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


class LocksDurabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_locks_is_atomic_and_leaves_no_temp_file(self):
        write_locks(self.folder, {"aspect": "16:9"})
        self.assertEqual(read_locks(self.folder)["aspect"], "16:9")
        self.assertFalse((self.folder / "locks.json.tmp").exists())

    def test_failed_rename_keeps_the_previous_locks_intact(self):
        write_locks(self.folder, {"aspect": "16:9"})
        before = (self.folder / "locks.json").read_bytes()
        with patch("pathlib.Path.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_locks(self.folder, {"aspect": "9:16"})
        self.assertEqual((self.folder / "locks.json").read_bytes(), before)
        self.assertEqual(read_locks(self.folder)["aspect"], "16:9")

    def test_corrupt_locks_are_quarantined_and_reported_not_silently_reset(self):
        path = self.folder / "locks.json"
        path.write_text("{这不是 JSON", encoding="utf-8")
        with self.assertLogs("locks", level="ERROR") as caught:
            result = read_locks(self.folder)
        self.assertEqual(result, blank_locks())
        self.assertFalse(path.exists())
        quarantined = list(self.folder.glob("locks.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_text(encoding="utf-8"), "{这不是 JSON")
        self.assertTrue(any("隔离" in line for line in caught.output))

    def test_non_object_locks_are_quarantined(self):
        (self.folder / "locks.json").write_text("[]", encoding="utf-8")
        with self.assertLogs("locks", level="ERROR"):
            self.assertEqual(read_locks(self.folder), blank_locks())
        self.assertEqual(len(list(self.folder.glob("locks.json.corrupt-*"))), 1)

    def test_corrupt_run_state_is_quarantined_with_billing_warning(self):
        path = self.folder / "run_state.json"
        path.write_text('{"steps": ', encoding="utf-8")
        with self.assertLogs("end.render_loop", level="ERROR") as caught:
            state = load_run_state(self.folder)
        self.assertEqual(state, empty_state())
        self.assertFalse(path.exists())
        quarantined = list(self.folder.glob("run_state.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_text(encoding="utf-8"), '{"steps": ')
        self.assertTrue(any("重复计费" in line for line in caught.output))

    def test_non_object_run_state_is_quarantined(self):
        (self.folder / "run_state.json").write_text('"text"', encoding="utf-8")
        with self.assertLogs("end.render_loop", level="ERROR"):
            self.assertEqual(load_run_state(self.folder), empty_state())
        self.assertEqual(len(list(self.folder.glob("run_state.json.corrupt-*"))), 1)


class LockAnswerSerializationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self.project_id = "a1b2c3d4e511"
        created = "2026-01-01T00:00:00+08:00"
        write_project({
            "id": self.project_id,
            "brief": "雨夜等车。",
            "messages": [],
            "title": "锁",
            "status": "gate",
            "stage": "锁定",
            "script": "",
            "storyboard": "",
            "image_prompts": "",
            "error": None,
            "events": [],
            "tasks": [],
            "progress": {
                "percent": 12,
                "phase": "lock_wait",
                "message": "锁定",
                "pipeline": {"current": "script", "action": "wait", "passed": False},
                "question": {"id": "model", "kind": "single", "reply": "选模型", "options": [], "cards": []},
            },
            "model": "fake-model",
            "template": "short-drama-director",
            "created_at": created,
            "started_at": created,
            "updated_at": created,
            "finished_at": None,
        })

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _assert_held_during_write(self, real_write):
        def checked(folder, locks):
            self.assertTrue(
                project_lock(self.project_id)._is_owned(),
                "locks.json 写入时未持有 project_lock",
            )
            return real_write(folder, locks)

        return checked

    def test_answer_lock_holds_project_lock_across_write(self):
        from end.db import read_project

        project = read_project(self.project_id)
        with patch("end.server.write_locks", side_effect=self._assert_held_during_write(canonical_locks.write_locks)):
            answer_lock(project, "h3")
        self.assertEqual(read_locks(project_dir(self.project_id))["model"], "h3")

    def test_run_lock_turn_holds_project_lock_across_write(self):
        with patch("end.server.write_locks", side_effect=self._assert_held_during_write(canonical_locks.write_locks)):
            run_lock_turn(self.project_id)


if __name__ == "__main__":
    unittest.main()
