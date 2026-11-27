"""SF-03/SF-04: opinion candidates pass truncation and skeleton/lock gates.

run_opinion_task must not store a truncated, empty, or lock-violating
candidate; accept_as_is(source=opinion) must re-check before writing.
Direct calls keep these tests off the task queue and off any model.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, write_project
from end.script_opinion import _load, run_opinion_task, set_opinion_model
from end.script_repair import _save_candidate, official_script
from end.script_review import content_hash, set_reviewer
from end.server import RpcError, rpc_call
from tests.offline_guard import install, uninstall

_SCRIPT = "她留在镇上教书。"
_BRIEF = "原来她留在镇上。"
_GOOD = "她离开小镇去看海。"
_SEGMENT = "## Segment 1（00:00 - 00:15）\n出场：她\n她离开小镇去看海。"
_SHORT_TOTAL = "## EP001-SC01｜外·小镇·日（0s - 30s）\n出场：她\n她离开小镇去看海。"
_RESTORE_ME = "成片时长秒：30 秒\n\n## EP001-SC01｜外·小镇·日（0s - 60s）\n出场：她\n她离开小镇去看海。"
_WRONG_SPEAKER = "## EP001-SC01｜外·小镇·日（0s - 60s）\n出场：她\n他：你好。\n她离开小镇去看海。"


def setUpModule():
    install()


def tearDownModule():
    uninstall()


class OpinionCandidateGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self.tasks = []

        def submit(task):
            self.tasks.append(task.kind)
            return True

        def no_render(*_args, **_kwargs):
            raise AssertionError("paid render")

        self._patches = [
            patch("subprocess.Popen", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client._spawn", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client.call", side_effect=AssertionError("offline: no rpc")),
            patch("end.ai_client.ask_text", side_effect=AssertionError("offline: no model")),
            patch("end.server.submit_agent_task", side_effect=submit),
            patch("end.server.start_render_thread", side_effect=no_render),
            patch("end.server._start_explicit_render", side_effect=no_render),
        ]
        for item in self._patches:
            item.start()
        set_reviewer(lambda _messages: '{"issues":[]}')

    def tearDown(self):
        set_opinion_model(None)
        set_reviewer(None)
        for item in reversed(self._patches):
            item.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _project(self):
        created = "2026-01-01T00:00:00+08:00"
        write_project({
            "id": "a1b2c3d4e511",
            "brief": _BRIEF,
            "messages": [],
            "title": "意见门",
            "status": "gate",
            "stage": "剧本候选",
            "script": _SCRIPT,
            "storyboard": "",
            "image_prompts": "",
            "error": None,
            "events": [],
            "tasks": [],
            "progress": {
                "percent": 48,
                "phase": "gate_script",
                "message": "剧本候选",
                "pipeline": {"current": "script", "action": "wait", "passed": False},
                "question": {"id": "script_candidate", "kind": "single", "reply": "看候选", "options": ["保持原稿"], "cards": []},
            },
            "model": "fake-model",
            "template": "short-drama-director",
            "created_at": created,
            "started_at": created,
            "updated_at": created,
            "finished_at": None,
        })
        folder = project_dir("a1b2c3d4e511")
        (folder / "_内部_").mkdir(parents=True, exist_ok=True)
        (folder / "_内部_" / "剧本.md").write_text(_SCRIPT + "\n", encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps({"script": _SCRIPT}, ensure_ascii=False), encoding="utf-8")
        _save_candidate(folder, {
            "status": "blocked",
            "reason": "需要人工确认",
            "candidate": "",
            "rejected_text": "",
            "attempts": 2,
            "needs_human": True,
            "source_hash": "x",
            "requirements_hash": "y",
            "issues_hash": "z",
        })
        return folder

    def _token(self, folder):
        from end.script_repair import load_candidate
        from end.script_revision import revision_token

        return revision_token("a1b2c3d4e511", official_script(folder), load_candidate(folder))

    def _opinion_item(self, folder, state="pending", body=""):
        token = self._token(folder)
        item = {
            "opinion_id": "op1",
            "opinion_revision": 1 if state == "ready" else 0,
            "opinion": "让她离开小镇。",
            "base": "official",
            "base_hash": content_hash(_SCRIPT),
            "requirements_hash": content_hash(_BRIEF),
            "base_token": token,
            "identity": "id1",
            "state": state,
            "queued": True,
            "model_spent": state == "ready",
            "generation": 1,
            "candidate_text": body,
            "error": "",
        }
        payload = {
            "active_id": "op1",
            "calls": {"id1": 1} if state == "ready" else {},
            "items": {"op1": item},
            "confirmed": {},
            "idempotency": {},
        }
        (folder / "_内部_" / "剧情意见.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return token

    def _run_task(self, produced):
        folder = self._project()
        self._opinion_item(folder)
        set_opinion_model(lambda _messages: produced)
        run_opinion_task("a1b2c3d4e511", "op1", 1)
        return folder, _load(folder)["items"]["op1"]

    def test_truncated_finish_reason_fails_and_is_not_stored(self):
        folder, item = self._run_task({"text": _GOOD, "finish_reason": "length"})
        self.assertEqual(item["state"], "failed")
        self.assertIn("截断", item["error"])
        self.assertEqual(item["candidate_text"], "")
        self.assertEqual(item["opinion_revision"], 0)
        self.assertEqual(official_script(folder), _SCRIPT)

    def test_truncated_incomplete_reason_fails_and_is_not_stored(self):
        _folder, item = self._run_task({"text": _GOOD, "incomplete_reason": "max_output_tokens"})
        self.assertEqual(item["state"], "failed")
        self.assertIn("截断", item["error"])
        self.assertEqual(item["candidate_text"], "")

    def test_empty_body_fails(self):
        for produced in ("", "   ", {"text": ""}, {"text": "  ", "finish_reason": "stop"}):
            _folder, item = self._run_task(produced)
            self.assertEqual(item["state"], "failed", produced)
            self.assertIn("正文", item["error"])
            self.assertEqual(item["candidate_text"], "")

    def test_plain_prose_candidate_is_stored(self):
        _folder, item = self._run_task(_GOOD)
        self.assertEqual(item["state"], "ready")
        self.assertEqual(item["candidate_text"], _GOOD)
        self.assertEqual(item["opinion_revision"], 1)
        self.assertEqual(item["error"], "")

    def test_nonconforming_scene_heading_fails_machine_check(self):
        _folder, item = self._run_task(_SEGMENT)
        self.assertEqual(item["state"], "failed")
        self.assertIn("机检", item["error"])
        self.assertIn("锁定格式", item["error"])
        self.assertEqual(item["candidate_text"], "")

    def test_duration_sum_violation_fails_machine_check(self):
        from end.locks import write_locks

        folder = self._project()
        write_locks(folder, {"duration_seconds": 60})
        self._opinion_item(folder)
        set_opinion_model(lambda _messages: _SHORT_TOTAL)
        run_opinion_task("a1b2c3d4e511", "op1", 1)
        item = _load(folder)["items"]["op1"]
        self.assertEqual(item["state"], "failed")
        self.assertIn("合计", item["error"])
        self.assertEqual(item["candidate_text"], "")

    def test_lock_line_is_restored_before_store(self):
        from end.locks import write_locks

        folder = self._project()
        write_locks(folder, {"duration_seconds": 60})
        self._opinion_item(folder)
        set_opinion_model(lambda _messages: _RESTORE_ME)
        run_opinion_task("a1b2c3d4e511", "op1", 1)
        item = _load(folder)["items"]["op1"]
        self.assertEqual(item["state"], "ready")
        self.assertIn("成片时长秒：60 秒", item["candidate_text"])
        self.assertNotIn("成片时长秒：30 秒", item["candidate_text"])

    def test_speaker_outside_cast_fails_machine_check(self):
        _folder, item = self._run_task(_WRONG_SPEAKER)
        self.assertEqual(item["state"], "failed")
        self.assertIn("说话人", item["error"])
        self.assertEqual(item["candidate_text"], "")

    def _accept(self, token, body, key):
        return rpc_call("projects.script_revision.accept_as_is", {
            "id": "a1b2c3d4e511",
            "acknowledge_risk": True,
            "base_token": token,
            "idempotency_key": key,
            "source": "opinion",
            "text_hash": content_hash(body),
            "opinion_id": "op1",
            "opinion_revision": 1,
        })

    def test_accept_rejects_a_lock_violating_candidate(self):
        folder = self._project()
        token = self._opinion_item(folder, state="ready", body=_SEGMENT)
        with self.assertRaises(RpcError) as caught:
            self._accept(token, _SEGMENT, "bad-1")
        self.assertEqual(caught.exception.data["reason"], "machine_check_failed")
        self.assertFalse(caught.exception.data["official_saved"])
        self.assertEqual(official_script(folder), _SCRIPT)
        self.assertEqual((folder / "_内部_" / "剧本.md").read_text(encoding="utf-8").strip(), _SCRIPT)
        self.assertEqual(self.tasks, [])

    def test_accept_writes_a_clean_candidate_and_attaches_intent(self):
        from end.script_opinion import intent_for_script

        folder = self._project()
        token = self._opinion_item(folder, state="ready", body=_GOOD)
        view = self._accept(token, _GOOD, "good-1")
        self.assertEqual(view["source"], "opinion")
        self.assertTrue(view["official_saved"])
        self.assertEqual(official_script(folder), _GOOD)
        self.assertEqual(intent_for_script(folder, content_hash(_GOOD))["opinion"], "让她离开小镇。")
        self.assertEqual(self.tasks, ["write"])


if __name__ == "__main__":
    unittest.main()
