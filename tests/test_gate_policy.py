"""Declarative gate policy tests (docs/gate-policy.md §8).

Offline by design (tests/offline_guard.py): no PG, no model calls. Covers
normalize facts, the predicate DSL, per-row recorded gate views, budget
exhaustion -> fallback, signature idempotency, the watchdog, accept_as_is
param computation, intake resolvers, mode persistence, the server RPC entry,
and the --explain CLI.
"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end import gate_policy as g
from end.script_review import content_hash, row_context_hash, story_context
from end.script_revision import revision_token


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


PID = "a1b2c3d4e5f6"


def gate_view(current="script", phase="gate_script", passed=False, options=None,
              question_id=None, status="gate", brief="取出小茶瓶。", pipeline=None,
              **top):
    pipe = {"current": current, "passed": passed}
    pipe.update(pipeline or {})
    question = {"id": question_id if question_id is not None else current,
                "options": list(options or [])}
    view = {
        "status": status,
        "brief": brief,
        "progress": {"phase": phase, "pipeline": pipe, "question": question},
        "option_effects": {},
        "render_recovery": "",
        "generation_hold": "",
    }
    view.update(top)
    return view


# --- facts -----------------------------------------------------------------

class NormalizeFactsTest(unittest.TestCase):
    def test_fact_names_are_exactly_docs_section4(self):
        facts = g.normalize(gate_view(), {})
        expected = {
            "status", "phase", "current", "passed", "check", "repairs", "auto_retries",
            "worker_exhausted", "budget_exhausted", "question_id", "options",
            "all_options_reject", "has_video", "has_error", "can_reply", "render_recovery",
            "generation_hold", "needs_human_storyboard", "has_storyboard_draft", "aspect", "brief",
            "stage_age_s", "stall_paused", "semantic_blocked", "semantic_soft_unpassed",
            "render_failed", "render_step", "render_epoch",
        }
        self.assertEqual(set(facts), expected)

    def test_budget_exhausted_semantics(self):
        for pipe in ({"worker_exhausted": True}, {"repairs": 3}, {"auto_retries": 3}, {"machine_repairs": 3}):
            facts = g.normalize(gate_view(pipeline=pipe), {})
            self.assertTrue(facts["budget_exhausted"], pipe)
        facts = g.normalize(gate_view(pipeline={"repairs": 2, "auto_retries": 1}), {})
        self.assertFalse(facts["budget_exhausted"])

    def test_all_options_reject_wildcard_and_per_option(self):
        view = gate_view(options=["再审一次", "接受可疑项并出片"])
        view["option_effects"] = {"*": {"effect": "reject"}}
        self.assertTrue(g.normalize(view, {})["all_options_reject"])
        view["option_effects"] = {"再审一次": {"effect": "reject"}, "接受可疑项并出片": {"effect": "reject"}}
        self.assertTrue(g.normalize(view, {})["all_options_reject"])
        view["option_effects"] = {"再审一次": {"effect": "reject"}}
        self.assertFalse(g.normalize(view, {})["all_options_reject"])
        self.assertFalse(g.normalize(gate_view(options=[]), {})["all_options_reject"])

    def test_needs_human_storyboard_and_draft(self):
        view = gate_view(current="storyboard", phase="gate_storyboard",
                         pipeline={"report": "分镜未完成：缺镜号"}, options=["补全"])
        facts = g.normalize(view, {})
        self.assertTrue(facts["needs_human_storyboard"])
        self.assertFalse(facts["has_storyboard_draft"])
        view["storyboard"] = "## S01\n动作：x"
        self.assertTrue(g.normalize(view, {})["has_storyboard_draft"])
        keep = gate_view(current="storyboard", phase="gate_storyboard",
                         pipeline={"report": "机检没过"}, options=["根据建议修改", "先用这一稿继续"])
        kf = g.normalize(keep, {})
        self.assertFalse(kf["needs_human_storyboard"])
        self.assertTrue(kf["has_storyboard_draft"])

    def test_render_recovery_is_bool_and_aspect_from_brief_or_locks(self):
        view = gate_view()
        view["render_recovery"] = "projects.render"
        facts = g.normalize(view, {})
        self.assertIs(facts["render_recovery"], True)
        self.assertEqual(g.normalize(gate_view(brief="画幅：9:16"), {})["aspect"], "9:16")
        self.assertEqual(g.normalize(gate_view(brief="无"), {"aspect": "21:9"})["aspect"], "21:9")

    def test_can_reply_fallback_without_field(self):
        self.assertTrue(g.normalize(gate_view(), {})["can_reply"])
        self.assertFalse(g.normalize(gate_view(status="writing", phase="writing"), {})["can_reply"])
        self.assertTrue(g.normalize(gate_view(status="done", phase="prompts_ready"), {})["can_reply"])


# --- predicate DSL ---------------------------------------------------------

class PredicateDSLTest(unittest.TestCase):
    def setUp(self):
        self.facts = {"n": 5, "s": "gate", "opts": ["继续", "精修"], "b": True, "empty": ""}

    def test_eq_scalar(self):
        self.assertTrue(g._eval_condition(self.facts, "s", "gate"))
        self.assertFalse(g._eval_condition(self.facts, "s", "done"))
        self.assertTrue(g._eval_condition(self.facts, "b", True))

    def test_in_membership_and_list_equality(self):
        self.assertTrue(g._eval_condition(self.facts, "s", {"in": ["gate", "done"]}))
        self.assertFalse(g._eval_condition(self.facts, "s", {"in": ["done"]}))
        self.assertTrue(g._eval_condition(self.facts, "opts", {"in": [["继续", "精修"], ["继续"]]}))
        self.assertFalse(g._eval_condition(self.facts, "opts", {"in": [["继续"]]}))

    def test_gt_lt(self):
        self.assertTrue(g._eval_condition(self.facts, "n", {"gt": 3}))
        self.assertFalse(g._eval_condition(self.facts, "n", {"gt": 5}))
        self.assertTrue(g._eval_condition(self.facts, "n", {"lt": 9}))
        self.assertFalse(g._eval_condition(self.facts, "n", {"lt": 5}))
        self.assertFalse(g._eval_condition(self.facts, "s", {"gt": 1}))

    def test_exists(self):
        self.assertTrue(g._eval_condition(self.facts, "s", {"exists": True}))
        self.assertFalse(g._eval_condition(self.facts, "missing", {"exists": True}))
        self.assertTrue(g._eval_condition(self.facts, "missing", {"exists": False}))

    def test_not_and_and(self):
        self.assertTrue(g._eval_condition(self.facts, "s", {"not": "done"}))
        self.assertFalse(g._eval_condition(self.facts, "s", {"not": "gate"}))
        self.assertTrue(g._eval_condition(self.facts, "n", {"gt": 1, "lt": 9}))
        self.assertFalse(g._eval_condition(self.facts, "n", {"gt": 1, "lt": 3}))

    def test_unknown_operator_fails_closed(self):
        self.assertFalse(g._eval_condition(self.facts, "s", {"regex": ".*"}))

    def test_match_first_hit_wins_and_and_across_keys(self):
        rows = [
            {"id": "a", "when": {"s": "gate", "n": {"gt": 10}}},
            {"id": "b", "when": {"s": "gate", "n": {"gt": 1}}},
            {"id": "c", "when": {"s": "gate"}},
        ]
        self.assertEqual(g.match(self.facts, rows)["id"], "b")
        self.assertIsNone(g.match({"s": "done"}, rows))


# --- table integrity -------------------------------------------------------

class TableIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.table = g.load_table()

    def test_rows_have_required_fields_and_chinese_note(self):
        for mode, rows in self.table.items():
            ids = [r["id"] for r in rows]
            self.assertEqual(len(ids), len(set(ids)), mode)
            for row in rows:
                self.assertIn("when", row, row.get("id"))
                self.assertIn("do", row, row.get("id"))
                self.assertIn("fallback", row, row.get("id"))
                note = row.get("note") or ""
                self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in note), row["id"])

    def test_fallback_targets_exist(self):
        for mode, rows in self.table.items():
            ids = {r["id"] for r in rows}
            for row in rows:
                fb = row["fallback"]
                self.assertTrue(fb == "error" or fb in ids, (mode, row["id"], fb))

    def test_fast_covers_docs_section7_stop_points(self):
        ids = {r["id"] for r in self.table["fast"]}
        required = {
            "fast-intake-drill", "fast-intake-lock", "fast-intake-aspect",
            "fast-script-continue", "fast-script-suspect", "fast-script-accept",
            "fast-script-semantic-repair",
            "fast-stage-revise", "fast-storyboard-keep", "fast-storyboard-fill",
            "fast-storyboard-complete", "fast-script-candidate-adopt",
            "fast-script-candidate-keep", "fast-asset-choice", "fast-delivery-render",
            "fast-technical-repair", "fast-technical-render", "fast-error-retry",
            "fast-error-giveup", "fast-prompts-ready",
            "fast-write-stall-pause", "fast-write-stall-resume",
            "fast-render-failed-retry", "fast-render-failed-error",
            "fast-unmatched-human",
        }
        self.assertTrue(required <= ids, required - ids)

    def test_fast_has_no_silent_stop(self):
        """每条 status 都命中或有兜底行：fast 不允许 match=None 的静默停（案例6 类）。"""
        rows = self.table["fast"]
        progressing = {"drilling", "writing", "building", "rendering"}
        for status in ("drilling", "writing", "building", "rendering", "gate",
                       "paused", "done", "error", "", "unknown-status"):
            view = gate_view(status=status, phase="", current="", question_id="", options=[])
            hit = g.match(g.normalize(view, {}), rows)
            if status in progressing:
                # 推进中允许无命中（不是停点），但绝不允许停点无命中。
                continue
            self.assertIsNotNone(hit, status)
        self.assertEqual(rows[-1]["id"], "fast-unmatched-human")
        self.assertEqual(rows[-1]["do"], {"wait_human": True})

    def test_render_recovery_rows_placement_and_bounds(self):
        rows = self.table["fast"]
        ids = [r["id"] for r in rows]
        # 有界渲染恢复行：紧跟看门狗行之后、其余动作行之前（案例6 优先级）。
        self.assertEqual(ids[:4], ["fast-write-stall-pause", "fast-write-stall-resume",
                                   "fast-render-failed-retry", "fast-render-failed-error"])
        retry = [r for r in rows if r["id"] == "fast-render-failed-retry"][0]
        error = [r for r in rows if r["id"] == "fast-render-failed-error"][0]
        self.assertEqual(retry["do"], {"rpc": "projects.reset", "params": {}})
        self.assertLessEqual(int(retry["budget"]["model"]), 2)
        self.assertEqual(retry["fallback"], "fast-render-failed-error")
        self.assertEqual(error["do"], {"error": True})
        # 安全：两条恢复行都只在 render_failed 为真时命中（用户手动暂停为假）。
        for row in (retry, error):
            self.assertIs(row["when"]["render_failed"], True)
            self.assertEqual(row["when"]["status"], "paused")
            self.assertIs(row["when"]["has_video"], False)

    def test_when_only_references_section4_fact_names(self):
        allowed = set(g.normalize(gate_view(), {}))
        for rows in self.table.values():
            for row in rows:
                for name in row["when"]:
                    self.assertIn(name, allowed, (row["id"], name))


# --- per-row recorded gate views (match + action) --------------------------

class PerRowMatchTest(unittest.TestCase):
    def _cases(self):
        return [
            ("fast-done", gate_view(status="done", phase="done", current="", question_id="", has_video=True),
             {"rpc": "projects.media_urls"}),
            ("fast-error-retry", gate_view(status="error", phase="images", current="", question_id="", error="boom"),
             {"rpc": "projects.reset"}),
            ("fast-prompts-ready", gate_view(status="done", phase="prompts_ready", current="", question_id=""),
             {"rpc": "projects.render"}),
            ("fast-delivery-render", gate_view(current="feed", phase="gate_feed",
                pipeline={"semantic_scope": "delivery"}, options=["再审一次", "接受可疑项并出片"],
                render_recovery="projects.render", option_effects={"*": {"effect": "reject"}}),
             {"rpc": "projects.render"}),
            ("fast-technical-repair", gate_view(current="feed", phase="gate_machine",
                pipeline={"check": "machine", "generation_hold": "technical"}, options=["根据建议修改"],
                generation_hold="technical", render_recovery="projects.render"),
             {"rpc": "projects.send_message", "text": "根据建议修改"}),
            ("fast-intake-drill", gate_view(status="drilling", phase="drill_wait", current="", question_id=""),
             {"rpc": "projects.send_message"}),
            ("fast-intake-lock", gate_view(status="drilling", phase="lock_wait", current="", question_id="track",
                options=["① 国内剧", "② 海外剧", "③ 解说叙事", "④ 其他"]),
             {"rpc": "projects.send_message", "text": "① 国内剧"}),
            ("fast-intake-aspect", gate_view(status="drilling", phase="aspect_wait", current="", question_id="",
                brief="拍一支片子。画幅：9:16"),
             {"rpc": "projects.send_message", "text": "9:16"}),
            ("fast-script-candidate-adopt", gate_view(phase="gate_script", question_id="script_candidate",
                options=["采用这版剧本", "保持原稿"]),
             {"rpc": "projects.send_message", "text": "采用这版剧本"}),
            ("fast-script-candidate-keep", gate_view(phase="gate_script", question_id="script_candidate",
                options=["再修一次", "保持原稿"]),
             {"rpc": "projects.send_message", "text": "保持原稿"}),
            ("fast-asset-choice", gate_view(current="asset", phase="gate_asset", question_id="asset_repair_choice",
                options=["补上「五官 10 项锁定」", "交给模型改这一块"]),
             {"rpc": "projects.send_message", "text": "补上「五官 10 项锁定」"}),
            ("fast-script-continue", gate_view(passed=True, options=["继续", "精修"]),
             {"rpc": "projects.send_message", "text": "继续"}),
            ("fast-script-semantic-repair", gate_view(passed=True,
                pipeline={"semantic_status": "suspect", "current": "script"},
                options=["接受可疑项并继续", "根据建议修改"]),
             {"rpc": "projects.send_message", "text": "根据建议修改"}),
            ("fast-script-suspect", gate_view(passed=True, options=["接受可疑项并继续", "根据建议修改"]),
             {"rpc": "projects.send_message", "text": "接受可疑项并继续"}),
            ("fast-technical-script-confirm", gate_view(phase="gate_machine", question_id="script",
                pipeline={"generation_hold": "technical", "check": "machine"},
                options=["根据建议修改"], generation_hold="technical"),
             {"rpc": "projects.script_revision.accept_as_is"}),
            ("fast-script-blocked-repair", gate_view(passed=False,
                pipeline={"semantic_status": "blocked", "current": "script"}, options=["根据建议修改"]),
             {"rpc": "projects.send_message", "text": "根据建议修改"}),
            ("fast-script-accept", gate_view(passed=False, options=["根据建议修改"]),
             {"rpc": "projects.script_revision.accept_as_is"}),
            ("fast-script-machine-repair", gate_view(phase="gate_machine",
                pipeline={"check": "machine", "machine_repairs": 1}, options=["根据建议修改"]),
             {"rpc": "projects.send_message", "text": "根据建议修改"}),
            ("fast-script-machine-error", gate_view(phase="gate_machine",
                pipeline={"check": "machine", "machine_repairs": 3}, options=["根据建议修改"]),
             {"error": True}),
            ("fast-storyboard-fill", gate_view(current="storyboard", phase="gate_storyboard",
                pipeline={"report": "分镜是空的"}, options=["补写分镜"]),
             {"rpc": "projects.send_message", "text": "补写分镜"}),
            ("fast-storyboard-complete", gate_view(current="storyboard", phase="gate_storyboard",
                pipeline={"report": "分镜未完成：缺镜号"}, options=["补全"], storyboard="## S01\n动作：x"),
             {"rpc": "projects.send_message", "text": "补全"}),
            ("fast-storyboard-keep", gate_view(current="storyboard", phase="gate_storyboard",
                pipeline={"report": "机检没过", "worker_exhausted": True},
                options=["根据建议修改", "先用这一稿继续"]),
             {"rpc": "projects.send_message", "text": "先用这一稿继续"}),
            ("fast-stage-revise", gate_view(current="asset", phase="gate_asset",
                pipeline={"worker_exhausted": True}, options=["根据建议修改"]),
             {"rpc": "projects.send_message", "text": "根据建议修改"}),
            ("fast-passed-gate", gate_view(current="asset", phase="gate_asset", passed=True, options=["继续"]),
             {"rpc": "projects.send_message", "text": "继续"}),
            ("fast-gate-unknown", gate_view(current="recon", phase="gate_intel", passed=False, options=["继续"]),
             {"wait_human": True}),
        ]

    def test_each_row_hits_and_builds_expected_action(self):
        rows = g.load_table()["fast"]
        for row_id, view, expect in self._cases():
            with self.subTest(row=row_id):
                facts = g.normalize(view, {})
                hit = g.match(facts, rows)
                self.assertIsNotNone(hit, row_id)
                self.assertEqual(hit["id"], row_id)
                if expect.get("rpc") == "projects.script_revision.accept_as_is":
                    # Resolved params need a real folder; covered by AcceptParamsTest.
                    self.assertEqual(hit["do"]["rpc"], expect["rpc"])
                    continue
                directive = g._build(hit, facts, {"id": PID, "messages": []}, view, {}, None)
                if expect.get("error"):
                    self.assertTrue(directive.get("error"))
                    self.assertIsNone(directive["rpc"])
                elif expect.get("wait_human"):
                    self.assertTrue(directive["wait_human"])
                    self.assertIsNone(directive["rpc"])
                else:
                    self.assertEqual(directive["rpc"], expect["rpc"])
                    self.assertFalse(directive["wait_human"])
                    if "text" in expect:
                        self.assertEqual(directive["params"].get("text"), expect["text"])

    def test_refine_gates_wait_human_and_intake_auto(self):
        rows = g.load_table()["refine"]
        hit = g.match(g.normalize(gate_view(), {}), rows)
        self.assertEqual(hit["id"], "refine-gate-human")
        self.assertTrue(g._build(hit, {}, {"id": PID}, gate_view(), {}, None)["wait_human"])
        lock = gate_view(status="drilling", phase="lock_wait", current="", question_id="source",
                         options=["① 原创", "② 改编", "③ 对标爆款", "④ 热点速成"])
        hit = g.match(g.normalize(lock, {}), rows)
        self.assertEqual(hit["id"], "refine-intake-lock")
        self.assertEqual(g._build(hit, g.normalize(lock, {}), {"id": PID}, lock, {}, None)["params"]["text"], "① 原创")


# --- decide: budget / fallback / sig / watchdog / persistence --------------

class DecideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "policy.db"
        db._CONN = None
        db.DATA.mkdir()
        self.folder = db.project_dir(PID)
        self.folder.mkdir(parents=True)

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _project(self, view, mode="fast", policy=None):
        project = {
            "id": PID, "brief": view.get("brief", ""), "status": view["status"],
            "messages": [], "events": [], "tasks": [], "mode": mode,
            "progress": dict(view.get("progress") or {}),
            "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00",
        }
        if policy is not None:
            project["progress"]["pipeline"] = dict(project["progress"].get("pipeline") or {})
            project["progress"]["pipeline"]["policy"] = policy
        db.write_project(project)
        g.write_mode(self.folder, mode)
        return db.read_project(PID)

    def test_decide_persists_policy_and_event(self):
        view = gate_view(current="asset", phase="gate_asset", pipeline={"worker_exhausted": True},
                         options=["根据建议修改"])
        project = self._project(view)
        directive = g.decide(project, view, {})
        self.assertEqual(directive["rule_id"], "fast-stage-revise")
        fresh = db.read_project(PID)
        policy = fresh["progress"]["pipeline"]["policy"]
        self.assertEqual(policy["counts"]["fast-stage-revise"], 1)
        self.assertEqual(policy["last_rule"], "fast-stage-revise")
        self.assertEqual(policy["last_sig"], g.compute_sig(g.normalize(view, {})))
        self.assertIn("started_at", policy)
        self.assertTrue(any(e.get("rule_id") == "fast-stage-revise" for e in fresh["events"]))

    def test_sig_idempotency_does_not_increment(self):
        view = gate_view(current="asset", phase="gate_asset", pipeline={"worker_exhausted": True},
                         options=["根据建议修改"])
        project = self._project(view)
        first = g.decide(project, view, {})
        again = g.decide(db.read_project(PID), view, {})
        self.assertEqual(first["rule_id"], again["rule_id"])
        self.assertEqual(first["params"], again["params"])
        policy = db.read_project(PID)["progress"]["pipeline"]["policy"]
        self.assertEqual(policy["counts"]["fast-stage-revise"], 1)

    def test_budget_exhaustion_walks_fallback_to_error(self):
        view = gate_view(current="asset", phase="gate_asset", pipeline={"worker_exhausted": True},
                         options=["根据建议修改"])
        policy = {"counts": {"fast-stage-revise": 1}, "last_sig": "old", "last_rule": "fast-stage-revise",
                  "started_at": time.time()}
        project = self._project(view, policy=policy)
        directive = g.decide(project, view, {})
        self.assertEqual(directive["rule_id"], "fast-stage-error")
        self.assertTrue(directive.get("error"))
        self.assertIsNone(directive["rpc"])

    def test_watchdog_timeout_falls_back_even_on_same_sig(self):
        view = gate_view(current="asset", phase="gate_asset", pipeline={"worker_exhausted": True},
                         options=["根据建议修改"])
        sig = g.compute_sig(g.normalize(view, {}))
        policy = {"counts": {"fast-stage-revise": 1}, "last_sig": sig, "last_rule": "fast-stage-revise",
                  "started_at": time.time() - (g.PROJECT_WALL_S + 10)}
        project = self._project(view, policy=policy)
        directive = g.decide(project, view, {})
        self.assertTrue(directive.get("error"))
        self.assertEqual(directive["rule_id"], "fast-stage-error")

    def test_no_match_returns_wait_directive(self):
        """无命中绝不静默 no-op：交人工（wait_human）且不带自动动作。"""
        view = gate_view(status="writing", phase="writing", current="script", question_id="")
        project = self._project(view)
        directive = g.decide(project, view, {})
        self.assertIsNone(directive["rpc"])
        self.assertTrue(directive["wait_human"])
        self.assertEqual(directive["rule_id"], "")

    def test_refine_mode_gate_waits_human(self):
        view = gate_view()
        project = self._project(view, mode="refine")
        directive = g.decide(project, view, {})
        self.assertEqual(directive["rule_id"], "refine-gate-human")
        self.assertTrue(directive["wait_human"])


# --- accept_as_is param computation ----------------------------------------

class AcceptParamsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "accept.db"
        db._CONN = None
        db.DATA.mkdir()
        self.folder = db.project_dir(PID)
        (self.folder / "_内部_").mkdir(parents=True)
        self.brief = "取出小茶瓶。"
        self.script = "# 第001集｜茶瓶\n\n出场：女主\n\n▲ 女主取出小茶瓶。\n"
        (self.folder / "_内部_" / "剧本.md").write_text(self.script, encoding="utf-8")

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _reviews(self, status):
        ctx = content_hash(story_context(self.folder, self.brief))
        row = {"script_hash": content_hash(self.script), "base_context_hash": ctx,
               "context_hash": ctx, "status": status, "reason": "x", "issues": []}
        (self.folder / "reviews.json").write_text(json.dumps({"script": row}, ensure_ascii=False), encoding="utf-8")
        return row

    def _project(self, view):
        project = {"id": PID, "brief": self.brief, "status": view["status"], "messages": [],
                   "events": [], "tasks": [], "mode": "fast",
                   "progress": dict(view.get("progress") or {}),
                   "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00"}
        db.write_project(project)
        g.write_mode(self.folder, "fast")
        return db.read_project(PID)

    def test_blocked_script_computes_real_accept_as_is_params(self):
        from end.script_repair import load_candidate, official_script

        self._reviews("blocked")
        view = gate_view(passed=False, options=["根据建议修改"], brief=self.brief)
        directive = g.decide(self._project(view), view, {})
        self.assertEqual(directive["rpc"], "projects.script_revision.accept_as_is")
        params = directive["params"]
        official = official_script(self.folder)
        self.assertEqual(params["source"], "official")
        self.assertIs(params["acknowledge_risk"], True)
        self.assertEqual(params["text_hash"], content_hash(official))
        self.assertEqual(params["base_token"], revision_token(PID, official, load_candidate(self.folder)))
        self.assertTrue(params["idempotency_key"])

    def test_passed_review_uses_send_message_continue(self):
        self._reviews("passed")
        view = gate_view(passed=True, options=["继续"], brief=self.brief)
        directive = g.decide(self._project(view), view, {})
        self.assertEqual(directive["rpc"], "projects.send_message")
        self.assertEqual(directive["params"]["text"], "继续")

    def test_empty_official_is_bounded_error(self):
        (self.folder / "_内部_" / "剧本.md").write_text("", encoding="utf-8")
        self._reviews("blocked")
        view = gate_view(passed=False, options=["根据建议修改"], brief=self.brief)
        directive = g.decide(self._project(view), view, {})
        self.assertTrue(directive.get("error"))


# --- intake resolvers ------------------------------------------------------

class IntakeResolverTest(unittest.TestCase):
    def test_duration_from_brief(self):
        view = gate_view(status="drilling", phase="lock_wait", current="", question_id="duration",
                         options=[], brief="拍一支 45秒 的片子。")
        facts = g.normalize(view, {})
        self.assertEqual(g._resolve_text("@intake", facts, {"id": PID}, view), "45秒")
        view["brief"] = "拍一支片子。"
        self.assertEqual(g._resolve_text("@intake", g.normalize(view, {}), {"id": PID}, view), "30秒")

    def test_lock_default_validated_against_shown_options(self):
        view = gate_view(status="drilling", phase="lock_wait", current="", question_id="combat",
                         options=["R2 商业高燃", "R3 玄幻大招"])
        facts = g.normalize(view, {})
        # default R1 not shown -> fall back to first shown option
        self.assertEqual(g._resolve_text("@intake", facts, {"id": PID}, view), "R2 商业高燃")

    def test_drill_advance_pick(self):
        project = {"id": PID, "messages": [{"role": "assistant", "content": "选一个", "options": ["其他", "继续"]}]}
        view = gate_view(status="drilling", phase="drill_wait", current="", question_id="")
        self.assertEqual(g._resolve_text("@drill", g.normalize(view, {}), project, view), "继续")
        empty = {"id": PID, "messages": []}
        self.assertEqual(g._resolve_text("@drill", g.normalize(view, {}), empty, view), "按你推荐的方向继续")

    def test_asset_choice_prefers_local_phrase(self):
        view = gate_view(current="asset", phase="gate_asset", question_id="asset_repair_choice",
                         options=["交给模型改这一块", "补上「声纹」"])
        self.assertEqual(g._resolve_text("@asset_choice", g.normalize(view, {}), {"id": PID}, view), "补上「声纹」")
        view["progress"]["question"]["options"] = ["交给模型改这一块"]
        self.assertEqual(g._resolve_text("@asset_choice", g.normalize(view, {}), {"id": PID}, view), "交给模型改这一块")


# --- mode persistence + server RPC -----------------------------------------

class ModeAndServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "mode.db"
        db._CONN = None
        db.DATA.mkdir()

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def test_normalize_mode(self):
        import end.server as server

        self.assertEqual(server.normalize_mode("fast"), "fast")
        self.assertEqual(server.normalize_mode("FAST"), "fast")
        self.assertEqual(server.normalize_mode("refine"), "refine")
        self.assertEqual(server.normalize_mode(None), "refine")
        self.assertEqual(server.normalize_mode("nonsense"), "refine")

    def test_mode_sidecar_roundtrip(self):
        folder = db.project_dir(PID)
        self.assertEqual(g.read_mode(folder), "refine")
        g.write_mode(folder, "fast")
        self.assertEqual(g.read_mode(folder), "fast")

    def test_method_entry_metadata(self):
        import end.server as server

        entry = server.METHODS["policy.decide"]
        self.assertEqual(entry["audience"], "user")
        self.assertEqual(entry["owner_param"], "id")
        self.assertIs(entry["admin_only"], False)
        self.assertIs(entry["track"], True)
        self.assertTrue(callable(entry["handler"]))

    def test_rpc_policy_decide_dispatches_to_interpreter(self):
        import end.server as server

        project = {"id": PID, "brief": "x", "status": "gate", "mode": "fast",
                   "progress": {"phase": "gate_script", "pipeline": {"current": "script", "passed": False},
                                "question": {"id": "script", "options": ["根据建议修改"]}},
                   "messages": [], "events": [], "tasks": [],
                   "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00"}
        db.write_project(project)
        g.write_mode(db.project_dir(PID), "fast")
        with patch.object(server.gate_policy, "decide", return_value={"rule_id": "stub"}) as stub:
            out = server.rpc_call("policy.decide", {"id": PID})
        self.assertEqual(out, {"rule_id": "stub"})
        called_project = stub.call_args[0][0]
        self.assertEqual(called_project["mode"], "fast")

    def test_create_stores_mode_and_views_expose_it(self):
        import end.server as server

        def fake_start(project, user_id=None):
            db.write_project(project)

        with patch.object(server, "start_drill", side_effect=fake_start), \
                patch.object(server, "submit_agent_task", return_value=True):
            view = server.rpc_create_project({"brief": "拍一支片子。", "mode": "fast",
                                                "route_pack": "wan3-30"})
        self.assertEqual(view["mode"], "fast")
        pid = view["id"]
        self.assertEqual(g.read_mode(db.project_dir(pid)), "fast")
        tick = server.rpc_tick_project({"id": pid})
        self.assertEqual(tick["mode"], "fast")
        menu = server.menu_view(db.read_project(pid))
        self.assertEqual(menu["mode"], "fast")


# --- --explain CLI ---------------------------------------------------------

class ExplainTest(unittest.TestCase):
    def test_explain_is_pure_and_prints_hit(self):
        view = gate_view(passed=True, options=["继续", "精修"])
        result = g.explain(view, {}, "fast")
        self.assertEqual(result["hit"]["id"], "fast-script-continue")
        self.assertEqual(result["mode"], "fast")
        self.assertIn("sig", result)

    def test_main_explain_json_argument(self):
        import io
        from contextlib import redirect_stdout

        view = gate_view(current="asset", phase="gate_asset", pipeline={"worker_exhausted": True},
                         options=["根据建议修改"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = g._main(["--explain", json.dumps(view, ensure_ascii=False), "--mode", "fast"])
        self.assertEqual(code, 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["hit"]["id"], "fast-stage-revise")

    def test_main_explain_folder_reports_render_facts(self):
        """人工复核工具：--folder 读真实 run_state.json，直接打印案例6 命中行。"""
        import io
        from contextlib import redirect_stdout

        tmp = tempfile.TemporaryDirectory()
        folder = Path(tmp.name)
        (folder / "run_state.json").write_text(json.dumps(
            {"paused": True, "paused_by": "failure", "current_step": "图1",
             "steps": {"图1": {"kind": "image", "status": "failed", "epoch": 0}}},
            ensure_ascii=False), encoding="utf-8")
        view = {"status": "paused", "brief": "x", "progress": {
            "phase": "paused", "pipeline": {"current": "feed", "passed": True},
            "question": {"id": "", "options": []}}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = g._main(["--explain", json.dumps(view, ensure_ascii=False),
                            "--mode", "fast", "--folder", str(folder)])
        printed = json.loads(buf.getvalue())
        tmp.cleanup()
        self.assertEqual(code, 0)
        self.assertIs(printed["facts"]["render_failed"], True)
        self.assertEqual(printed["facts"]["render_step"], "图1")
        self.assertEqual(printed["hit"]["id"], "fast-render-failed-retry")
        self.assertEqual(printed["hit"]["do"]["rpc"], "projects.reset")


class RenderFailureFactsTest(unittest.TestCase):
    """案例6 事实来源：run_state.json 的 paused_by/current_step（docs §4）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run_state(self, **over):
        state = {"phase": "paused", "paused": True, "paused_by": "failure",
                 "pause_reason": "上游没有返回图片", "current_step": "图1",
                 "steps": {"图1": {"kind": "image", "status": "failed", "error": "no image generated", "epoch": 0}}}
        state.update(over)
        (self.folder / "run_state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return state

    def test_folder_none_is_safe(self):
        facts = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {})
        self.assertIs(facts["render_failed"], False)
        self.assertEqual(facts["render_step"], "")
        self.assertEqual(facts["render_epoch"], "")

    def test_missing_folder_never_raises(self):
        facts = g.normalize({"status": "paused"}, {}, self.folder / "nope")
        self.assertIs(facts["render_failed"], False)

    def test_corrupt_run_state_is_ignored_not_mutated(self):
        path = self.folder / "run_state.json"
        path.write_text("{not json", encoding="utf-8")
        facts = g.normalize({"status": "paused"}, {}, self.folder)
        self.assertIs(facts["render_failed"], False)
        # 纯读：策略解释器绝不隔离/重命名 run_state（在途付费任务 id 在里面）。
        self.assertTrue(path.is_file())

    def test_failure_pause_sets_facts(self):
        self._run_state()
        facts = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {}, self.folder)
        self.assertIs(facts["render_failed"], True)
        self.assertEqual(facts["render_step"], "图1")
        self.assertEqual(facts["render_epoch"], "0")
        hit = g.match(facts, g.load_table()["fast"])
        self.assertEqual(hit["id"], "fast-render-failed-retry")
        self.assertEqual(g._build(hit, facts, {"id": PID}, {}, {}, self.folder)["rpc"], "projects.reset")

    def test_user_pause_never_render_failed(self):
        self._run_state(paused_by="user", current_step="图1",
                        steps={"图1": {"kind": "image", "status": "paused", "epoch": 0}})
        facts = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {}, self.folder)
        self.assertIs(facts["render_failed"], False)
        hit = g.match(facts, g.load_table()["fast"])
        self.assertEqual(hit["id"], "fast-unmatched-human")
        self.assertTrue(g._build(hit, facts, {"id": PID}, {}, {}, self.folder)["wait_human"])

    def test_cleared_pause_after_resume_not_render_failed(self):
        self._run_state(paused=False, paused_by="",
                        steps={"图1": {"kind": "image", "status": "done", "epoch": 1}})
        facts = g.normalize({"status": "rendering", "progress": {"phase": "videos"}}, {}, self.folder)
        self.assertIs(facts["render_failed"], False)

    def test_two_failures_of_same_step_are_different_stops(self):
        """reset 递增 epoch → 新 sig → 预算真的能耗尽（否则同 sig 幂等早返会无限 reset）。"""
        self._run_state()
        first = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {}, self.folder)
        self._run_state(steps={"图1": {"kind": "image", "status": "failed", "epoch": 1}})
        second = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {}, self.folder)
        self.assertNotEqual(g.compute_sig(first), g.compute_sig(second))
        # 同一次停点内重复 decide 仍是同 sig（幂等，不烧预算）。
        again = g.normalize({"status": "paused", "progress": {"phase": "paused"}}, {}, self.folder)
        self.assertEqual(g.compute_sig(second), g.compute_sig(again))


class WriteStallWatchdogTest(unittest.TestCase):
    """writing/building 无门静默卡死：看门狗 pause→resume 重踢一次，仍卡转错误卡。"""

    def _project(self, pid, age, stall_pause=False):
        now = time.time()
        return {"id": pid, "mode": "fast", "progress": {"pipeline": {"policy": {
            "stage": "asset", "stage_started_at": now - age, "counts": {},
            "stall_pause": stall_pause}}}}

    def _view(self, status="writing"):
        return {"status": status, "brief": "b", "progress": {"phase": status, "percent": 30,
                "pipeline": {"current": "asset", "action": "write", "worker_loop": True}}}

    def test_stalled_write_pauses_once(self):
        d = g.decide(self._project("w1", 300), self._view(), {})
        self.assertEqual(d["rule_id"], "fast-write-stall-pause")
        self.assertEqual(d["rpc"], "projects.pause")

    def test_watchdog_pause_auto_resumes(self):
        d = g.decide(self._project("w2", 300, stall_pause=True), self._view("paused"), {})
        self.assertEqual(d["rule_id"], "fast-write-stall-resume")
        self.assertEqual(d["rpc"], "projects.resume")

    def test_user_pause_not_auto_resumed(self):
        d = g.decide(self._project("w3", 300, stall_pause=False), self._view("paused"), {})
        self.assertNotEqual(d["rule_id"], "fast-write-stall-resume")

    def test_fresh_write_not_stalled(self):
        d = g.decide(self._project("w4", 5), self._view(), {})
        self.assertNotIn(d["rule_id"], ("fast-write-stall-pause", "fast-write-stall-resume"))


class ScriptGatePhaseTest(unittest.TestCase):
    """技术校验停点若归属剧本确认失效，仍允许 accept_as_is 重新确认（否则死循环）。"""

    def _proj(self, phase, qid="script", hold=None):
        return {"status": "gate", "progress": {"phase": phase,
                "question": {"id": qid}, "pipeline": {"generation_hold": hold or ""}}}

    def test_gate_script_allowed(self):
        from end.script_revision import _at_script_gate
        self.assertTrue(_at_script_gate(self._proj("gate_script")))

    def test_gate_machine_technical_script_allowed(self):
        from end.script_revision import _at_script_gate
        self.assertTrue(_at_script_gate(self._proj("gate_machine", hold="technical")))

    def test_gate_machine_non_script_denied(self):
        from end.script_revision import _at_script_gate
        self.assertFalse(_at_script_gate(self._proj("gate_machine", qid="asset", hold="technical")))
        self.assertFalse(_at_script_gate(self._proj("gate_machine", hold=None)))


class SemanticSoftRepairOnceTest(unittest.TestCase):
    """语义审查不过(suspect/failed)自动修复一次；第二次仍不过不再修，按原稿接受。"""

    def _view(self, status="suspect"):
        return gate_view(passed=True, pipeline={"semantic_status": status, "current": "script"},
                         options=["接受可疑项并继续", "根据建议修改"])

    def _proj(self, pid, counts):
        return {"id": pid, "mode": "fast", "progress": {"pipeline": {"policy": {
            "counts": counts, "last_sig": "", "last_rule": ""}}}}

    def test_first_failure_repairs_once(self):
        with patch("end.db.write_project"):
            d = g.decide(self._proj("s1", {}), self._view(), {})
        self.assertEqual(d["rule_id"], "fast-script-semantic-repair")
        self.assertEqual(d["rpc"], "projects.send_message")
        self.assertEqual(d["params"]["text"], "根据建议修改")

    def test_second_failure_accepts_no_second_repair(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "_内部_").mkdir(parents=True)
        (folder / "_内部_" / "剧本.md").write_text("## S01\n动作：她捡起手机。", encoding="utf-8")
        with patch("end.db.project_dir", return_value=folder), patch("end.db.write_project"):
            d = g.decide(self._proj("s2", {"fast-script-semantic-repair": 1}), self._view(), {})
        self.assertEqual(d["rule_id"], "fast-script-accept")
        self.assertEqual(d["rpc"], "projects.script_revision.accept_as_is")

    def test_failed_status_also_repairs_once(self):
        with patch("end.db.write_project"):
            d = g.decide(self._proj("s3", {}), self._view("failed"), {})
        self.assertEqual(d["rule_id"], "fast-script-semantic-repair")


class ErrorStickyTest(unittest.TestCase):
    """有界错误一旦对某 sig 报过，重复 decide 不再增计数/写事件（防刷屏）。"""

    def test_error_repeat_is_idempotent(self):
        view = gate_view(current="asset", phase="gate_asset", passed=False,
                         pipeline={"repairs": 3, "current": "asset"}, options=["根据建议修改"])
        facts = g.normalize(view, {})
        sig = g.compute_sig(facts)
        now = time.time()
        project = {"id": "e1", "mode": "fast", "progress": {"pipeline": {"policy": {
            "counts": {"fast-stage-error": 1}, "last_sig": sig, "last_rule": "fast-stage-error",
            "started_at": now - 10000, "stage": "asset", "stage_started_at": now - 10000}}}}
        with patch("end.db.write_project") as wp:
            d1 = g.decide(project, view, {})
            d2 = g.decide(project, view, {})
        self.assertTrue(d1.get("error"))
        self.assertEqual(d2["rule_id"], d1["rule_id"])
        self.assertEqual(wp.call_count, 0)  # 幂等早返，不写库不写事件


class RenderFailedPublicHelperTest(unittest.TestCase):
    """server.tick 透出用的公共 render_failed(view, folder)：仅失败暂停为真。"""

    def _run_state(self, paused_by):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        Path(d.name, "run_state.json").write_text(json.dumps(
            {"paused": True, "paused_by": paused_by, "current_step": "图16",
             "steps": {"图16": {"epoch": 1}}}), encoding="utf-8")
        return d.name

    def test_failure_pause_true(self):
        self.assertTrue(g.render_failed({"status": "paused"}, self._run_state("failure")))

    def test_user_pause_false(self):
        self.assertFalse(g.render_failed({"status": "paused"}, self._run_state("user")))

    def test_missing_or_bad_folder_false(self):
        self.assertFalse(g.render_failed({"status": "paused"}, None))
        self.assertFalse(g.render_failed({"status": "paused"}, "/no/such/dir"))

    def test_not_paused_false(self):
        self.assertFalse(g.render_failed({"status": "rendering"}, self._run_state("failure")))


class AspectChoiceTest(unittest.TestCase):
    """The client's UI aspect (create params.aspect) must win over brief/default."""

    def test_normalize_prefers_locked_aspect(self):
        view = {"brief": "一个短片", "status": "drilling", "progress": {"phase": "aspect_wait"}}
        facts = g.normalize(view, {"aspect": "21:9"})
        self.assertEqual(facts["aspect"], "21:9")

    def test_resolve_aspect_uses_facts_not_brief(self):
        facts = {"aspect": "21:9", "brief": "一个短片", "options": ["16:9", "9:16", "21:9"]}
        self.assertEqual(g._resolve_text("@aspect", facts, {}, {}), "21:9")
        facts["question_id"] = "aspect"
        self.assertEqual(g._resolve_text("@intake", facts, {}, {}), "21:9")

    def test_create_locks_client_aspect(self):
        import end.server as server
        from locks import read_locks

        with patch.object(server, "start_drill", lambda p, **kw: db.write_project(p)):
            view = server.rpc_create_project({"brief": "一个短片", "mode": "fast", "aspect": "21:9",
                                                "route_pack": "wan3-30"})
        pid = view["id"]
        self.assertEqual(read_locks(db.project_dir(pid)).get("aspect"), "21:9")
        self.assertEqual(view.get("mode"), "fast")


if __name__ == "__main__":
    unittest.main()
