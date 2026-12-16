"""Offline contract for accepting one named manuscript. Fakes are not accuracy."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, read_project, write_project
from end.script_repair import _save_candidate, load_candidate, official_script
from end.script_review import (
    content_hash,
    downstream_allowed,
    issue_fingerprint,
    load_reviews,
    review_delivery,
    review_script,
    save_reviews,
    set_reviewer,
    story_context,
)
from end.server import RpcError, resume_agent_tasks, rpc_call

_SCRIPT = "正式原稿。她抬手，指尖凝聚出一瓶。"
_DRAFT = "未采用候选。她抬手，从袖中取出一瓶。"
_ISSUE = {
    "location": "第1场",
    "evidence": "指尖凝聚出一瓶",
    "category": "causal",
    "severity": "block",
    "reason": "因果不一致",
    "owner": "script",
    "revision": "只改这一处，不要重写全文",
}


# 离线守卫：tests/worker_model.py 的桥接把 critic 角色交给真实的
# Agents.text.complete_text → invoke_text 链。不拦的话 invoke_text 经
# responses_client 用 load_dotenv 读未跟踪 .env 的真实 key 发真实网络请求
# （几十秒），撑大队列 Event.wait / wait_until_idle 时序窗，批量/并发下偶发判红。
# responses_client 是读 key、建 HTTP 客户端的工厂——真正的请求边界；把它换成
# 确定性离线桩后，预算、图、输出解析、parse_critic 整条语义链照常走完。
_CRITIC_ACCEPT = '{"verdict": "accept", "issues": []}'


class _OfflineTextClient:
    """Deterministic stand-in for the OpenAI client ``responses_client`` builds.

    Every turn answers an accept verdict with no issues, so the critic lets each
    stage pass and the auto-chain reaches prompts_ready offline. ``_client`` is
    None so ``_call_with_deadline`` never starts its socket-abort watcher.
    """

    _client = None

    class responses:
        @staticmethod
        def create(**_kwargs):
            return {
                "status": "completed",
                "output_text": _CRITIC_ACCEPT,
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": _CRITIC_ACCEPT}],
                    }
                ],
            }


class ScriptAcceptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self.tasks = []
        self.fail_submit = 0
        real_render = __import__("end.server", fromlist=["start_render_thread"]).start_render_thread

        def submit(task):
            if task.kind != "write":
                raise AssertionError("accept queued %s" % task.kind)
            if self.fail_submit:
                self.fail_submit -= 1
                raise RuntimeError("队列拒绝")
            self.tasks.append((task.kind, task.project_id))
            return True

        def no_render(*_args, **_kwargs):
            raise AssertionError("paid render")

        self._patches = [
            patch("subprocess.Popen", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client._spawn", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client.call", side_effect=AssertionError("offline: no rpc")),
            patch("end.ai_client.ask_text", side_effect=AssertionError("offline: no model")),
            # accept 流程不跑 worker（submit 已假）、审稿走 set_reviewer：
            # 构造文本客户端即越界真实模型调用，与 ask_text 守卫同口径。
            patch("AI.qwen_api.graph.responses_client", side_effect=AssertionError("offline: no text client")),
            patch("end.server.submit_agent_task", side_effect=submit),
            patch("end.server.start_render_thread", side_effect=no_render),
            patch("end.server._start_explicit_render", side_effect=no_render),
        ]
        del real_render
        for item in self._patches:
            item.start()
        set_reviewer(lambda _messages: json.dumps({"issues": []}, ensure_ascii=False))

    def tearDown(self):
        set_reviewer(None)
        from end.server import agent_queue

        agent_queue().stop()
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
            "brief": "取出小茶瓶。",
            "messages": [],
            "title": "按稿",
            "status": "gate",
            "stage": "剧本",
            "script": "项目字段里的旧稿",
            "storyboard": "",
            "image_prompts": "",
            "error": None,
            "events": [],
            "tasks": [],
            "progress": {
                "percent": 48,
                "phase": "gate_script",
                "message": "剧本",
                "pipeline": {"current": "script", "action": "wait", "passed": False, "semantic_status": "blocked", "semantic_scope": "script"},
                "question": {"id": "script", "kind": "single", "reply": "审稿未通过", "options": ["根据建议修改"], "cards": []},
            },
            "model": "fake-model",
            "template": "short-drama-director",
            "created_at": created,
            "started_at": created,
            "updated_at": created,
            "finished_at": None,
        })
        folder = project_dir("a1b2c3d4e511")
        internal = folder / "_内部_"
        internal.mkdir(parents=True, exist_ok=True)
        (internal / "剧本.md").write_text(_SCRIPT + "\n", encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps({"script": _SCRIPT}, ensure_ascii=False), encoding="utf-8")
        context = content_hash(story_context(folder, "取出小茶瓶。"))
        save_reviews(folder, {
            "script": {
                "status": "blocked",
                "issues": [_ISSUE],
                "script_hash": content_hash(_SCRIPT),
                "context_hash": context,
                "reason": "因果不一致",
            },
        })
        _save_candidate(folder, {
            "status": "blocked",
            "reason": "需要人工确认",
            "validation": {"stage": "judge", "source": "unbound_declaration", "evidence": "旧声明"},
            "candidate": "",
            "rejected_text": _DRAFT,
            "attempts": 2,
            "source_hash": "x",
            "requirements_hash": "y",
            "issues_hash": "z",
        })
        return folder

    def _get(self):
        return rpc_call("projects.script_revision.get", {"id": "a1b2c3d4e511"})

    def _accept(self, **extra):
        params = {"id": "a1b2c3d4e511", "acknowledge_risk": True}
        params.update(extra)
        return rpc_call("projects.script_revision.accept_as_is", params)

    def test_get_lists_sources_issues_and_refuses_a_passed_review(self):
        folder = self._project()
        view = self._get()
        official = view["accept_sources"][0]
        self.assertEqual(official["source"], "official")
        self.assertTrue(official["can_accept"])
        self.assertEqual(official["review_status"], "blocked")
        self.assertEqual(official["issue_state"], "reviewed")
        self.assertEqual(official["issues"][0]["evidence"], "指尖凝聚出一瓶")
        self.assertEqual(official["issues"][0]["fingerprint"], issue_fingerprint(_ISSUE))
        draft = view["accept_sources"][1]
        self.assertEqual(draft["source"], "draft")
        self.assertEqual(draft["draft_source"], "rejected_text")
        self.assertTrue(draft["can_accept"])
        self.assertIsNone(draft["issues"])
        self.assertEqual(draft["issue_state"], "unreviewed")
        self.assertEqual(draft["risk"]["from"], "repair_candidate")
        self.assertEqual(draft["risk"]["status"], "blocked")
        self.assertEqual(draft["risk"]["reason"], "需要人工确认")
        self.assertEqual(draft["risk"]["validation"]["evidence"], "旧声明")
        self.assertEqual(draft["related_review"]["applies_to"], "official")
        self.assertEqual(draft["related_review"]["status"], "blocked")
        self.assertEqual(view["accept_sources"][2]["can_accept"], False)
        self.assertTrue(view["editor_accept"]["can_accept"])
        self.assertTrue(view["editor_accept"]["saves_without_review"])
        self.assertFalse(view["human_accepted"])
        self.assertFalse(view["review_passed"])
        state = load_reviews(folder)
        state["script"]["status"] = "passed"
        save_reviews(folder, state)
        passed = self._get()["accept_sources"][0]
        self.assertFalse(passed["can_accept"])
        self.assertEqual(passed["unavailable_reason"], "review_passed")

    def test_accept_sources_name_the_script_version(self):
        folder = self._project()
        bare = {item["source"]: item for item in self._get()["accept_sources"]}
        self.assertEqual(bare["official"]["script_version"], "")
        self.assertEqual(bare["draft"]["script_version"], "")
        self.assertEqual(bare["opinion"]["script_version"], "")
        official = "- SCRIPT_VERSION：SCRIPT-V3\n" + _SCRIPT
        draft = "- SCRIPT_VERSION：SCRIPT-V2\n" + _DRAFT
        (folder / "_内部_" / "剧本.md").write_text(official + "\n", encoding="utf-8")
        row = load_candidate(folder)
        row["rejected_text"] = draft
        _save_candidate(folder, row)
        token = self._get()["base_token"]
        opinion = "- SCRIPT_VERSION：SCRIPT-V4-CANDIDATE\n意见候选。她放下瓶子离开。"
        (folder / "_内部_" / "剧情意见.json").write_text(json.dumps({
            "active_id": "op1",
            "calls": {},
            "items": {
                "op1": {
                    "opinion_id": "op1",
                    "opinion_revision": 1,
                    "state": "ready",
                    "base": "official",
                    "base_token": token,
                    "requirements_hash": content_hash("取出小茶瓶。"),
                    "candidate_text": opinion,
                    "opinion": "让她离开",
                    "identity": "same",
                }
            },
            "confirmed": {},
            "idempotency": {},
        }, ensure_ascii=False), encoding="utf-8")
        sources = {item["source"]: item for item in self._get()["accept_sources"]}
        self.assertEqual(sources["official"]["script_version"], "SCRIPT-V3")
        self.assertEqual(sources["draft"]["script_version"], "SCRIPT-V2")
        self.assertEqual(sources["opinion"]["script_version"], "SCRIPT-V4-CANDIDATE")

    def test_dirty_editor_is_not_saved_or_accepted(self):
        folder = self._project()
        token = self._get()["base_token"]
        script_bytes = (folder / "_内部_" / "剧本.md").read_bytes()
        candidate_bytes = (folder / "_内部_" / "剧本候选.json").read_bytes()
        with self.assertRaises(RpcError) as caught:
            self._accept(
                base_token=token,
                idempotency_key="dirty-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
                editor_baseline="official",
                editor_text_hash=content_hash(_SCRIPT + "未保存"),
            )
        self.assertEqual(caught.exception.data["reason"], "unsaved_edit")
        self.assertFalse(caught.exception.data["saved"])
        self.assertFalse(caught.exception.data["official_saved"])
        self.assertEqual((folder / "_内部_" / "剧本.md").read_bytes(), script_bytes)
        self.assertEqual((folder / "_内部_" / "剧本候选.json").read_bytes(), candidate_bytes)
        self.assertEqual(self.tasks, [])
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertNotIn("human_accept", load_reviews(folder))

    def test_editor_save_is_explicit_and_does_not_queue_review(self):
        folder = self._project()
        token = self._get()["base_token"]
        edited = _SCRIPT + "就按编辑区这份。"
        with self.assertRaises(RpcError) as missing:
            self._accept(
                base_token=token,
                idempotency_key="edit-1",
                source="editor",
                text=edited,
                text_hash=content_hash(edited),
            )
        self.assertEqual(missing.exception.data["reason"], "confirm_save_required")
        self.assertEqual(official_script(folder), _SCRIPT)
        view = self._accept(
            base_token=token,
            idempotency_key="edit-1",
                source="editor",
                text=edited,
                text_hash=content_hash(edited),
                accept_unreviewed_edit=True,
            )
        self.assertTrue(view["official_saved"])
        self.assertFalse(view["review_queued"])
        self.assertFalse(view["continue_paid"])
        self.assertEqual(view["continue_stage"], "asset")
        self.assertEqual(view["source"], "editor")
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        self.assertEqual(official_script(folder), edited)
        self.assertEqual(read_project("a1b2c3d4e511")["status"], "writing")
        self.assertNotEqual(read_project("a1b2c3d4e511")["progress"]["pipeline"].get("semantic_status"), "passed")
        project = read_project("a1b2c3d4e511")
        project["status"] = "gate"
        project["progress"]["phase"] = "gate_script"
        project["progress"]["pipeline"] = {"current": "script", "action": "wait", "passed": False, "semantic_status": "blocked"}
        project["progress"]["question"] = {"id": "script", "kind": "single", "reply": "审", "options": [], "cards": []}
        write_project(project)
        with patch("end.script_revision._write_script", side_effect=OSError("disk")):
            with self.assertRaises(RpcError) as failed_write:
                self._accept(
                    base_token=self._get()["base_token"],
                    idempotency_key="edit-rollback",
                    source="editor",
                    text=edited + "再改。",
                    text_hash=content_hash(edited + "再改。"),
                    accept_unreviewed_edit=True,
                )
        self.assertEqual(failed_write.exception.data["reason"], "archive_failed")
        self.assertFalse(failed_write.exception.data["saved"])
        self.assertEqual(official_script(folder), edited)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertEqual(load_reviews(folder)["script"]["script_hash"], content_hash(_SCRIPT))
        self.assertIsNone(load_reviews(folder)["human_accept"]["issues"])
        self.assertEqual(load_reviews(folder)["human_accept"]["issue_state"], "unreviewed")
        self.assertEqual(load_candidate(folder)["validation"]["evidence"], "旧声明")
        self.assertTrue(view["unreviewed_edit"])
        self.assertEqual(load_candidate(folder)["attempts"], 2)

    def test_official_accept_keeps_the_blocked_review_and_queues_one_write(self):
        folder = self._project()
        token = self._get()["base_token"]
        candidate_bytes = (folder / "_内部_" / "剧本候选.json").read_bytes()
        view = self._accept(
            base_token=token,
            idempotency_key="keep-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertFalse(view["official_saved"])
        self.assertFalse(view["review_queued"])
        self.assertFalse(view["continue_paid"])
        self.assertEqual(view["continue_state"], "queued")
        self.assertEqual(view["unresolved_issues"][0]["fingerprint"], issue_fingerprint(_ISSUE))
        again = self._accept(
            base_token=token,
            idempotency_key="keep-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(again["message"], view["message"])
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertEqual(load_reviews(folder)["script"]["issues"][0]["evidence"], "指尖凝聚出一瓶")
        self.assertEqual((folder / "_内部_" / "剧本候选.json").read_bytes(), candidate_bytes)
        self.assertEqual(load_candidate(folder)["attempts"], 2)
        self.assertTrue(downstream_allowed(folder, brief="取出小茶瓶。")[0])
        self.assertFalse(downstream_allowed(folder, brief="换成另一条要求")[0])

    def test_draft_promotion_does_not_cover_the_candidate_record(self):
        folder = self._project()
        token = self._get()["base_token"]
        candidate_bytes = (folder / "_内部_" / "剧本候选.json").read_bytes()
        view = self._accept(
            base_token=token,
            idempotency_key="draft-1",
                source="draft",
                text_hash=content_hash(_DRAFT),
                editor_baseline="official",
                editor_text_hash=content_hash(_SCRIPT),
            )
        self.assertTrue(view["official_saved"])
        self.assertEqual(view["source"], "draft")
        self.assertEqual(official_script(folder), _DRAFT)
        self.assertEqual((folder / "_内部_" / "剧本候选.json").read_bytes(), candidate_bytes)
        self.assertEqual(load_candidate(folder)["attempts"], 2)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertIsNone(load_reviews(folder)["human_accept"]["issues"])
        self.assertEqual(load_candidate(folder)["validation"]["evidence"], "旧声明")
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])

    def test_submit_failure_stays_pending_and_retry_queues_once(self):
        folder = self._project()
        token = self._get()["base_token"]
        self.fail_submit = 1
        with self.assertRaises(RpcError) as caught:
            self._accept(
                base_token=token,
                idempotency_key="queue-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(caught.exception.data["reason"], "continue_not_queued")
        self.assertTrue(caught.exception.data["saved"])
        self.assertTrue(caught.exception.data["retry_same_key"])
        self.assertFalse(caught.exception.data["official_saved"])
        parked = read_project("a1b2c3d4e511")
        self.assertEqual(parked["status"], "writing")
        self.assertTrue((parked.get("progress") or {}).get("lock_machine"))
        self.assertTrue(((parked.get("progress") or {}).get("pipeline") or {}).get("human_release"))
        self.assertEqual(self._get()["continue_state"], "pending")
        self.assertTrue(self._get()["continue_retryable"])
        self.assertEqual(self.tasks, [])
        retried = rpc_call("projects.script_revision.accept_retry", {"id": "a1b2c3d4e511", "base_token": token})
        self.assertEqual(retried["continue_state"], "queued")
        self.assertFalse(retried["continue_paid"])
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertEqual(load_candidate(folder)["attempts"], 2)

    def test_settled_script_is_not_rereviewed_and_delivery_keeps_new_conflicts(self):
        folder = self._project()
        calls = []

        def reviewer(messages):
            calls.append(messages)
            return json.dumps({"issues": []}, ensure_ascii=False)

        set_reviewer(reviewer)
        state = load_reviews(folder)
        state["human_accept"] = {
            "acknowledged": True,
            "script_hash": content_hash(_SCRIPT),
            "context_hash": content_hash(story_context(folder, "取出小茶瓶。")),
            "source": "official",
            "issue_state": "reviewed",
            "issues": [_ISSUE],
        }
        save_reviews(folder, state)
        skipped = review_script(folder, {"script": _SCRIPT}, brief="取出小茶瓶。", force=True)
        self.assertTrue(skipped["skipped_repeat"])
        self.assertEqual(calls, [])
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        changed = _SCRIPT + "她改了主意。"
        (folder / "_内部_" / "剧本.md").write_text(changed + "\n", encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps({"script": changed}, ensure_ascii=False), encoding="utf-8")
        review_script(folder, {"script": changed}, brief="取出小茶瓶。", force=True)
        self.assertEqual(len(calls), 1)
        (folder / "_内部_" / "剧本.md").write_text(_SCRIPT + "\n", encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps({"script": _SCRIPT}, ensure_ascii=False), encoding="utf-8")
        save_reviews(folder, state)
        calls.clear()
        review_script(folder, {"script": _SCRIPT}, brief="换成另一条要求", force=True)
        self.assertEqual(len(calls), 1)
        save_reviews(folder, state)

        calls.clear()
        historical = {"status": "blocked", "reason": "旧出片审查", "issues": [_ISSUE], "owner": "script"}
        state = load_reviews(folder)
        state["delivery"] = historical
        save_reviews(folder, state)
        with patch("end.script_review.generation_bundle", return_value=([{"text": "提示词", "hash": "h"}], "bundle")):
            row = review_delivery(folder, {"script": _SCRIPT}, brief="取出小茶瓶。", force=True)
        self.assertEqual(calls, [])
        self.assertEqual(row["semantic_review"], "retired")
        self.assertEqual(load_reviews(folder)["delivery"], historical)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")

    def test_opinion_source_names_the_candidate_and_does_not_call_a_model(self):
        from end.script_opinion import intent_for_script, set_opinion_model

        folder = self._project()
        token = self._get()["base_token"]
        body = "意见候选。她放下瓶子离开。"
        set_opinion_model(lambda _text, _opinion: (_ for _ in ()).throw(AssertionError("opinion model")))
        payload = {
            "active_id": "op1",
            "calls": {"same": 1},
            "items": {
                "op1": {
                    "opinion_id": "op1",
                    "opinion_revision": 1,
                    "state": "ready",
                    "base": "official",
                    "base_token": token,
                    "requirements_hash": content_hash("取出小茶瓶。"),
                    "candidate_text": body,
                    "opinion": "让她离开",
                    "identity": "same",
                }
            },
            "confirmed": {},
            "idempotency": {},
        }
        (folder / "_内部_" / "剧情意见.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        opinion_source = self._get()["accept_sources"][2]
        self.assertTrue(opinion_source["can_accept"])
        self.assertEqual(opinion_source["issue_state"], "unknown")
        self.assertIsNone(opinion_source["issues"])
        self.assertEqual(opinion_source["related_review"]["applies_to"], "official")
        self.assertEqual(opinion_source["related_review"]["status"], "blocked")
        with self.assertRaises(RpcError) as missing:
            self._accept(
                base_token=token,
                idempotency_key="op-1",
                source="opinion",
                text_hash=content_hash(body),
            )
        self.assertEqual(missing.exception.data["reason"], "invalid_request")
        self.assertEqual(official_script(folder), _SCRIPT)
        view = self._accept(
            base_token=token,
            idempotency_key="op-1",
            source="opinion",
            text_hash=content_hash(body),
            opinion_id="op1",
            opinion_revision=1,
        )
        self.assertEqual(view["source"], "opinion")
        self.assertTrue(view["official_saved"])
        self.assertFalse(view["review_queued"])
        self.assertFalse(view["continue_paid"])
        self.assertEqual(official_script(folder), body)
        self.assertEqual(load_candidate(folder)["attempts"], 2)
        self.assertEqual(json.loads((folder / "_内部_" / "剧情意见.json").read_text(encoding="utf-8"))["calls"]["same"], 1)
        self.assertEqual(intent_for_script(folder, content_hash(body))["opinion"], "让她离开")
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")

    def test_risk_flag_cross_project_and_passed_review_do_not_write(self):
        folder = self._project()
        token = self._get()["base_token"]
        with self.assertRaises(RpcError) as risk:
            self._accept(
                base_token=token,
                idempotency_key="risk-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
                acknowledge_risk=False,
            )
        self.assertEqual(risk.exception.data["reason"], "risk_not_acknowledged")
        from end.script_revision import revision_token
        other = revision_token("b1b2c3d4e512", _SCRIPT, load_candidate(folder))
        with self.assertRaises(RpcError) as foreign:
            self._accept(
                base_token=other,
                idempotency_key="other-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(foreign.exception.data["reason"], "token_mismatch")
        self.assertFalse(foreign.exception.data["saved"])
        state = load_reviews(folder)
        state["script"]["status"] = "passed"
        save_reviews(folder, state)
        with self.assertRaises(RpcError) as passed:
            self._accept(
                base_token=self._get()["base_token"],
                idempotency_key="passed-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(passed.exception.data["reason"], "review_passed")
        self.assertEqual(self.tasks, [])
        self.assertEqual(official_script(folder), _SCRIPT)

    def test_resume_after_the_write_does_not_submit_again(self):
        import end.server as server

        self._project()
        token = self._get()["base_token"]
        self._accept(
            base_token=token,
            idempotency_key="once-1",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        project = read_project("a1b2c3d4e511")
        project["status"] = "gate"
        project["progress"]["phase"] = "gate_asset"
        project["progress"]["pipeline"]["action"] = "wait"
        project["progress"]["pipeline"]["current"] = "asset"
        write_project(project)
        self.assertEqual(resume_agent_tasks(), 0)
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        stale = read_project("a1b2c3d4e511")
        stale["status"] = "writing"
        stale["progress"]["pipeline"]["action"] = "write"
        stale["progress"]["pipeline"]["human_release"] = True
        real_list = server.list_projects

        def racing_list():
            fresh = read_project("a1b2c3d4e511")
            fresh["status"] = "gate"
            fresh["progress"]["pipeline"]["action"] = "wait"
            write_project(fresh)
            return [stale]

        with patch("end.server.list_projects", side_effect=racing_list):
            self.assertEqual(resume_agent_tasks(), 0)
        self.assertEqual(self.tasks, [("write", "a1b2c3d4e511")])
        del real_list


class HumanReleaseWorkerTest(unittest.TestCase):
    """The accept write runs on the real queue. submit is not mocked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self.tasks = []
        self.fail_submit = 0
        self.calls = []
        self._patches = [
            patch("subprocess.Popen", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client._spawn", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client.call", side_effect=AssertionError("offline: no rpc")),
            patch("end.ai_client.ask_text", side_effect=AssertionError("offline: no model")),
            # critic 经桥接走真实 complete_text→invoke_text：只把网络边界
            # responses_client 换成确定性离线桩（accept 无意见），语义链照走，
            # 不再读 .env 发真实请求。
            patch("AI.qwen_api.graph.responses_client", return_value=_OfflineTextClient()),
            patch("end.server.start_render_thread", side_effect=AssertionError("paid render")),
            patch("end.server._start_explicit_render", side_effect=AssertionError("paid render")),
            patch("end.server.load_skill_pack", return_value="pack"),
            patch("end.server.template_policy", return_value=None),
            patch("end.stage_runner.check_feed", return_value=(0, "PASSED")),
        ]
        for item in self._patches:
            item.start()
        from tests.worker_model import install_worker_bridge

        install_worker_bridge()
        set_reviewer(lambda _messages: json.dumps({"issues": []}, ensure_ascii=False))

    def _project(self):
        return ScriptAcceptTest._project(self)

    def _get(self):
        return ScriptAcceptTest._get(self)

    def _accept(self, **extra):
        return ScriptAcceptTest._accept(self, **extra)

    def _writer(self, passed):
        # The accept write auto-chains asset→storyboard→feed→seam→prompts_ready.
        # Each stage (and each worker role) asks the fixture for its own draft, so
        # the fixture answers per stage instead of returning one asset blob for
        # every call. The asset answer is unchanged so a failed asset gate still
        # repairs inside its budget exactly as before. ``passed`` only drives the
        # mocked machine check; a passing chain reaches prompts_ready, a failing
        # asset still stops on the asset gate.
        def writer(brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None):
            self.calls.append(brief)
            entered = getattr(self, "writer_entered", None)
            release = getattr(self, "writer_release", None)
            if entered is not None:
                entered.set()
            if release is not None and not release.wait(5):
                raise AssertionError("writer barrier was not released")
            if "任务：分镜衔接" in brief or "阶段：seam" in brief or "segment-splicing/generator.md" in brief:
                return {"seam_ledger": {"entries": []}}
            if "任务：提示词封装" in brief or "sd-feed-engine/" in brief or ("任务：建议修补" in brief and "阶段：feed" in brief):
                return {"feed": "## 【封装单元 1/1】\n投喂正文"}
            if "任务：分镜" in brief or "sd-storyboard-engine/" in brief or ("任务：建议修补" in brief and "阶段：storyboard" in brief):
                return {"storyboard": "她进门。", "previs": "## 段 1\n第 1 格：人在门内。"}
            return {"image_prompts": "#### 图1\n小茶瓶\n", "assets": []}

        self._check = patch("end.stage_runner.check_stage", return_value=(passed, "" if passed else "图1 机检未通过"))
        self._model = patch("end.server.call_deepseek", side_effect=writer)
        self._write = patch("end.ai_client.write", side_effect=writer)
        self._check.start()
        self._model.start()
        self._write.start()

    def tearDown(self):
        from tests.worker_model import uninstall_worker_bridge

        uninstall_worker_bridge()
        for extra in (getattr(self, "_write", None), getattr(self, "_model", None), getattr(self, "_check", None)):
            if extra is not None:
                extra.stop()
        set_reviewer(None)
        from end.server import agent_queue

        agent_queue().stop()
        for item in reversed(self._patches):
            item.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _wait(self):
        from end.server import agent_queue

        # The accept write now auto-chains every intermediate stage in one task,
        # so idle takes longer than a single asset write (cold worker graphs
        # especially). Wait generously; a genuinely stuck queue still fails.
        self.assertTrue(agent_queue().wait_until_idle(30))

    def test_passing_asset_auto_chains_to_prompts_ready(self):
        from end.server import resume_agent_tasks

        self._writer(True)
        folder = self._project()
        token = self._get()["base_token"]
        view = self._accept(
            base_token=token,
            idempotency_key="real-pass",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self.assertEqual(view["continue_stage"], "asset")
        self.assertFalse(view["continue_paid"])
        self._wait()
        # 按稿继续后中间阶段全自动推进：资产/分镜/封装/衔接都被写到，不再停资产门。
        # writer 会被多阶段调用（区别于 submit：仍只排队 1 个 write task）。
        joined = "\n".join(self.calls)
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertIn("任务：分镜", joined)
        self.assertIn("任务：提示词封装", joined)
        self.assertIn("任务：分镜衔接", joined)
        self.assertGreater(len(self.calls), 1)
        saved = read_project("a1b2c3d4e511")
        err_log = folder / "error.log"
        detail = err_log.read_text(encoding="utf-8")[-1800:] if err_log.is_file() else saved.get("error")
        self.assertEqual(saved["status"], "done", detail)
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(pipeline["action"], "finish")
        self.assertNotIn("human_release", pipeline)
        for stage in ("script", "asset", "storyboard", "feed", "seam"):
            self.assertIn(stage, pipeline["accepted"])
        # 中间无「继续」gate 停点：终态没有问题卡，最后一条消息是提示词就绪。
        self.assertIsNone(saved["progress"].get("question"))
        self.assertTrue(saved["messages"][-1]["content"].startswith("提示词已就绪"))
        # 安全语义不变：正式稿没有被 accept 改写， blocked 审稿没有被标记通过。
        self.assertEqual(official_script(folder), _SCRIPT)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        # 安全语义不变：链跑完后 resume 不会再排第二个 write task。
        self.assertEqual(resume_agent_tasks(), 0)

    def test_failing_asset_stays_on_the_asset_gate_inside_the_repair_budget(self):
        from end.stage_runner import REPAIR_LIMIT

        self._writer(False)
        self._project()
        token = self._get()["base_token"]
        self._accept(
            base_token=token,
            idempotency_key="real-fail",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self._wait()
        saved = read_project("a1b2c3d4e511")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(saved["status"], "gate")
        self.assertEqual(saved["progress"]["phase"], "gate_asset")
        self.assertEqual(pipeline["current"], "asset")
        self.assertFalse(pipeline.get("passed"))
        # no-op 分账：首写是真实轮（repairs=1），空转轮记 noop_skips 不烧预算，
        # noop_stop 有界停门；仍停在资产门修复预算内（旧口径把空转算成 3）。
        self.assertEqual(pipeline.get("repairs"), 1)
        self.assertLessEqual(pipeline.get("repairs"), REPAIR_LIMIT)
        self.assertEqual(pipeline.get("noop_skips"), {"asset": 1})
        self.assertTrue(pipeline.get("noop_stop"))
        self.assertEqual(len(self.calls), 1)
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertTrue(all("任务：分镜" not in call and "任务：提示词封装" not in call for call in self.calls))

    def test_a_running_write_is_not_submitted_twice(self):
        from end.server import agent_queue, resume_agent_tasks

        self.writer_entered = threading.Event()
        self.writer_release = threading.Event()
        self._writer(True)
        self._project()
        token = self._get()["base_token"]
        view = self._accept(
            base_token=token,
            idempotency_key="real-hold",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self.assertEqual(view["continue_state"], "queued")
        self.assertTrue(self.writer_entered.wait(5))
        self.assertEqual(resume_agent_tasks(), 0)
        with self.assertRaises(RpcError) as busy:
            self._accept(
                base_token=token,
                idempotency_key="real-hold-2",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(busy.exception.data["reason"], "invalid_phase")
        self.assertFalse(busy.exception.data["saved"])
        self.writer_release.set()
        self.assertTrue(agent_queue().wait_until_idle(30))
        # 安全语义不变：运行中/结束后 resume 都没有再排第二个 write task。
        self.assertEqual(resume_agent_tasks(), 0)
        # 新行为：放开后这一个 task 自动链到 prompts_ready（writer 多阶段调用）。
        self.assertGreater(len(self.calls), 1)
        self.assertTrue(any("任务：分镜" in call for call in self.calls))
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")
        self.assertEqual(resume_agent_tasks(), 0)

    def test_flags_are_on_disk_before_submit_even_if_persist_is_slow(self):
        import time

        import end.server as server

        self._writer(True)
        real_remember = server.remember
        real_submit = server.submit_agent_task
        seen = {}

        def slow_remember(*args, **kwargs):
            time.sleep(0.3)
            return real_remember(*args, **kwargs)

        def submit(task):
            project = read_project(task.project_id)
            progress = project.get("progress") or {}
            seen["status"] = project.get("status")
            seen["lock_machine"] = bool(progress.get("lock_machine"))
            seen["human_release"] = bool((progress.get("pipeline") or {}).get("human_release"))
            seen["current"] = (progress.get("pipeline") or {}).get("current")
            return real_submit(task)

        self._project()
        token = self._get()["base_token"]
        with patch("end.server.remember", side_effect=slow_remember), patch(
            "end.server.submit_agent_task", side_effect=submit
        ):
            view = self._accept(
                base_token=token,
                idempotency_key="order-1",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
        self.assertEqual(view["continue_stage"], "asset")
        # 安全语义不变：即便 remember 落盘慢，submit 时这些旗标已经在盘上。
        self.assertEqual(seen["status"], "writing")
        self.assertTrue(seen["lock_machine"])
        self.assertTrue(seen["human_release"])
        self.assertEqual(seen["current"], "asset")
        self._wait()
        # 新行为：这一个 write task 自动链到 prompts_ready，中间不停资产门。
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertTrue(any("任务：分镜" in call for call in self.calls))
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")

    def test_ack_failure_does_not_queue_a_second_write(self):
        import end.script_accept as accept_mod

        self._writer(True)
        real_store = accept_mod._store

        def store(folder, entries):
            if any(isinstance(item, dict) and item.get("queued") for item in (entries or {}).values()):
                raise OSError("ack")
            return real_store(folder, entries)

        folder = self._project()
        token = self._get()["base_token"]
        with patch("end.script_accept._store", side_effect=store):
            with self.assertRaises(RpcError) as caught:
                self._accept(
                    base_token=token,
                    idempotency_key="ack-1",
                    source="official",
                    text_hash=content_hash(_SCRIPT),
                )
        self.assertEqual(caught.exception.data["reason"], "continue_ack_unconfirmed")
        self.assertTrue(caught.exception.data["saved"])
        self.assertTrue(caught.exception.data["retry_same_key"])
        self._wait()
        # 新行为：ack 失败前已排上的那一个 write task 自动链到 prompts_ready。
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["progress"]["phase"], "prompts_ready", saved.get("error"))
        self.assertTrue(any("任务：分镜" in call for call in self.calls))
        ran_once = len(self.calls)
        again = rpc_call("projects.script_revision.accept_retry", {"id": "a1b2c3d4e511", "base_token": token})
        self._wait()
        # 安全语义不变：retry 不会重跑生产写作——writer 调用数一个都不增，正式稿和
        # blocked 审稿结论原样，也没有出图。自动链后项目已 prompts_ready，ack 未确认
        # 的 record 会让 accept_retry 再排一个「finish」空跑 task（continue_state=queued，
        # 见 end/script_accept.py，非本次可改文件），但它不写任何阶段、不出图。
        self.assertEqual(len(self.calls), ran_once)
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")
        self.assertEqual(official_script(folder), _SCRIPT)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertIn(again["continue_state"], ("done", "queued"))

    def test_pending_restart_does_not_run_until_explicit_retry(self):
        import end.server as server

        self._writer(True)
        real_submit = server.submit_agent_task
        state = {"n": 0}

        def submit(task):
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("队列拒绝")
            return real_submit(task)

        self._project()
        token = self._get()["base_token"]
        with patch("end.server.submit_agent_task", side_effect=submit):
            with self.assertRaises(RpcError) as caught:
                self._accept(
                    base_token=token,
                    idempotency_key="pending-1",
                    source="official",
                    text_hash=content_hash(_SCRIPT),
                )
        self.assertEqual(caught.exception.data["reason"], "continue_not_queued")
        self.assertEqual(self._get()["continue_state"], "pending")
        self.assertTrue(self._get()["continue_retryable"])
        self.assertEqual(read_project("a1b2c3d4e511")["status"], "writing")
        self.assertEqual(server.resume_agent_tasks(), 0)
        self.assertEqual(self.calls, [])
        retried = rpc_call("projects.script_revision.accept_retry", {"id": "a1b2c3d4e511", "base_token": token})
        self.assertEqual(retried["continue_state"], "queued")
        self._wait()
        # 新行为：显式 retry 排上的这一个 write task 自动链到 prompts_ready。
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertTrue(any("任务：分镜" in call for call in self.calls))
        self.assertEqual(read_project("a1b2c3d4e511")["progress"]["phase"], "prompts_ready")
        # 安全语义不变：链跑完后 resume 不会再排第二个 write task。
        self.assertEqual(server.resume_agent_tasks(), 0)

    def test_false_submit_means_the_same_write_is_already_pending(self):
        from end.server import submit_agent_task
        from end.task_queue.queue import Task

        self.writer_entered = threading.Event()
        self.writer_release = threading.Event()
        self._writer(True)
        self._project()
        token = self._get()["base_token"]
        view = self._accept(
            base_token=token,
            idempotency_key="dedupe-1",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self.assertEqual(view["continue_state"], "queued")
        self.assertTrue(self.writer_entered.wait(5))
        # 安全语义不变：同一个 write 已在队里，再 submit 返回 False（去重）。
        self.assertFalse(submit_agent_task(Task("write", "a1b2c3d4e511", {})))
        self.writer_release.set()
        self._wait()
        # 新行为：这一个 task 自动链到 prompts_ready（writer 多阶段调用，submit 仍只 1 个）。
        self.assertGreater(len(self.calls), 1)
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")

    def test_confirmed_queued_restart_runs_one_write(self):
        from end.server import agent_queue, resume_agent_tasks

        self._writer(True)
        self._project()
        token = self._get()["base_token"]
        self._accept(
            base_token=token,
            idempotency_key="queued-restart",
            source="official",
            text_hash=content_hash(_SCRIPT),
        )
        self._wait()
        # 新行为：第一次按稿继续就自动链到 prompts_ready。
        self.assertEqual(read_project("a1b2c3d4e511")["progress"]["phase"], "prompts_ready")
        self.calls.clear()
        project = read_project("a1b2c3d4e511")
        project["status"] = "writing"
        project["progress"]["phase"] = "writing"
        project["progress"]["lock_machine"] = True
        project["progress"]["pipeline"]["action"] = "write"
        project["progress"]["pipeline"]["current"] = "asset"
        project["progress"]["pipeline"]["human_release"] = True
        # 重启模拟的是「剧本已确认、资产尚未写」的排队态（旧契约里链停在资产门，
        # accepted 自然只有 script）。自动链后终态 accepted 已满，这里显式回到
        # 资产待写态，才能如实检验「重启只跑一个 write task」。
        project["progress"]["pipeline"]["accepted"] = ["script"]
        project["progress"]["pipeline"]["passed"] = True
        project["progress"]["pipeline"]["repairs"] = 0
        write_project(project)
        agent_queue().stop()
        # 安全语义不变：重启只排上 1 个 write task。
        self.assertEqual(resume_agent_tasks(), 1)
        self._wait()
        # 新行为：这一个 task 自动链到 prompts_ready（writer 多阶段调用）。
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertTrue(any("任务：分镜" in call for call in self.calls))
        self.assertEqual(read_project("a1b2c3d4e511")["progress"]["phase"], "prompts_ready")
        # 安全语义不变：链跑完后 resume 不会再排第二个 write task。
        self.assertEqual(resume_agent_tasks(), 0)

    def test_a_normal_asset_write_still_continues_to_storyboard(self):
        from end.server import run_project

        self._writer(True)
        folder = self._project()
        project = read_project("a1b2c3d4e511")
        project["status"] = "writing"
        project["progress"]["phase"] = "writing"
        project["progress"]["lock_machine"] = True
        project["progress"]["pipeline"] = {
            "current": "asset",
            "accepted": ["script"],
            "action": "write",
            "passed": True,
            "only": "",
        }
        write_project(project)
        run_project("a1b2c3d4e511")
        self.assertTrue(any("任务：资产锁定" in call for call in self.calls))
        self.assertTrue(any("任务：分镜" in call for call in self.calls), [call[:80] for call in self.calls])
        self.assertNotEqual(read_project("a1b2c3d4e511")["progress"]["pipeline"]["current"], "asset")
        self.assertEqual(official_script(folder), _SCRIPT)


if __name__ == "__main__":
    unittest.main()
