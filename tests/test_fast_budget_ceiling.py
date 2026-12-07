"""Basic 项目级成本上限（架构 §3 B3，验收 §3.3）。

只有行级 budget.model 限单行、PROJECT_WALL_S 限单停点墙钟时，病态项目可在多个
不同停点之间来回逐行刷预算，累计出远超预期的模型调用。这里钉住 B3 的新能力：

- progress.pipeline.policy 维护 model_calls_total，只有推进类动作（rpc 非空）计数；
- 累计超上限 → 收敛到 {"error": true}（有界错误卡），绝不再逐行刷预算；
- 同 sig 的 ceiling 错误粘滞幂等（沿用 I5，不重复写库刷事件）；
- 用户手动暂停（paused_by=user）不计预算、也不被自动 resume/reset（I8）。

离线（tests/offline_guard）：不连 PG、不调模型；end.db 重绑到临时目录。
"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end import gate_policy as g

PID = "a1b2c3d4e5f6"


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def _view(status="gate", phase="gate_script", current="script", passed=False,
          question_id="script", options=None, brief="取出小茶瓶。", pipeline=None, **top):
    pipe = {"current": current, "passed": passed}
    pipe.update(pipeline or {})
    view = {
        "status": status,
        "brief": brief,
        "progress": {
            "phase": phase,
            "pipeline": pipe,
            "question": {"id": question_id, "options": list(options or [])},
        },
        "option_effects": {},
        "render_recovery": "",
        "generation_hold": "",
    }
    view.update(top)
    return view


def _lock_view(qid):
    """fast-intake-lock 停点：每个不同 question_id 都是一个新 sig（推进类）。"""
    return _view(status="drilling", phase="lock_wait", current="", question_id=qid, options=[])


class ProjectBudgetCeilingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "ceiling.db"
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

    def _project(self, view, policy=None):
        stored = db.read_project(PID) or {}
        stored_policy = ((stored.get("progress") or {}).get("pipeline") or {}).get("policy")
        project = {
            "id": PID, "brief": view.get("brief", ""), "status": view["status"],
            "messages": [], "events": [], "tasks": [], "mode": "fast",
            "progress": json.loads(json.dumps(view.get("progress") or {})),
            "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00",
        }
        pipeline = project["progress"].setdefault("pipeline", {})
        if policy is not None:
            pipeline["policy"] = policy
        elif stored_policy:
            pipeline["policy"] = stored_policy
        db.write_project(project)
        g.write_mode(self.folder, "fast")
        return db.read_project(PID)

    def decide(self, view, policy=None):
        return g.decide(self._project(view, policy=policy), view, {})

    def policy(self):
        return (db.read_project(PID).get("progress") or {}).get("pipeline", {}).get("policy") or {}

    # --- B3 主断言 ---------------------------------------------------------

    def test_total_model_calls_bounded(self):
        """病态项目逐行刷预算：跨不同停点各花满（各行 budget.model 都还没耗尽）时，
        项目级 model_calls_total 必须压过行级预算，收敛到有界错误而非继续派发。"""
        limit = g.load_project_model_call_limit()
        self.assertGreater(limit, 1)
        # 累计到 limit-1（前一轮项目已近乎花满）。
        first = self.decide(_lock_view("track"), policy={"counts": {}, "model_calls_total": limit - 1})
        self.assertIsNotNone(first.get("rpc"), first)
        self.assertEqual(self.policy()["model_calls_total"], limit)

        # 换一个全新停点（fast-intake-lock 自身预算 12 还没耗尽）→ 项目上限拦截。
        directive = self.decide(_lock_view("source"))
        self.assertTrue(directive.get("error"), directive)
        self.assertIsNone(directive["rpc"])
        self.assertEqual(directive["rule_id"], g.PROJECT_CEILING_RULE)
        self.assertEqual(self.policy()["model_calls_total"], limit, "超限不再累加")

    def test_model_calls_total_accumulates_across_distinct_stops(self):
        """累计真的在涨：5 个不同停点 → model_calls_total == 5。"""
        for i, qid in enumerate(("track", "source", "narration_kind", "reference_mode", "seam"), 1):
            directive = self.decide(_lock_view(qid))
            self.assertIsNotNone(directive.get("rpc"), qid)
            self.assertEqual(self.policy().get("model_calls_total", 0), i, qid)

    def test_ceiling_error_is_sticky_not_flickering(self):
        """超限后同 sig 重复 decide 不重复报错（I5 粘滞幂等，不写库不刷事件）。"""
        limit = g.load_project_model_call_limit()
        view = _lock_view("track")
        sig = g.compute_sig(g.normalize(view, {}, self.folder))
        now = time.time()
        policy = {
            "counts": {}, "model_calls_total": limit, "last_sig": sig,
            "last_rule": g.PROJECT_CEILING_RULE, "started_at": now - 10000,
            "stage": "", "stage_started_at": now - 10000,
        }
        project = self._project(view, policy=policy)
        with patch("end.db.write_project") as writer:
            first = g.decide(project, view, {})
            again = g.decide(project, view, {})
        self.assertTrue(first.get("error"))
        self.assertEqual(first["rule_id"], g.PROJECT_CEILING_RULE)
        self.assertEqual(again["rule_id"], first["rule_id"])
        self.assertEqual(writer.call_count, 0, "同 sig 粘滞：不得重复写库刷事件")

    def test_ceiling_note_offers_retry_escape(self):
        """撞顶错误卡必须给出路：note 明确「可手动重试」，不做沉默死胡同。
        Pro 层已删除：不得再承诺「转精修」逃生口（UI 无此入口）。"""
        limit = g.load_project_model_call_limit()
        self.decide(_lock_view("track"), policy={"counts": {}, "model_calls_total": limit - 1})
        directive = self.decide(_lock_view("source"))
        self.assertTrue(directive.get("error"))
        self.assertEqual(directive["rule_id"], g.PROJECT_CEILING_RULE)
        self.assertIn("手动重试", directive["note"])
        self.assertIn("推进次数上限", directive["note"])
        self.assertNotIn("精修", directive["note"])

    def test_user_pause_never_counts_or_autoresumes(self):
        """用户手动暂停（paused_by=user）不计预算、也不被自动 resume/reset（I8）。"""
        (self.folder / "run_state.json").write_text(json.dumps({
            "paused": True, "paused_by": "user", "current_step": "图1",
            "steps": {"图1": {"kind": "image", "status": "paused", "epoch": 0}},
        }, ensure_ascii=False), encoding="utf-8")
        view = _view(status="paused", phase="paused", current="feed", passed=True,
                     question_id="", options=[], pipeline={"current": "feed", "passed": True})
        directive = self.decide(view)
        self.assertIs(g.normalize(view, {}, self.folder)["render_failed"], False)
        self.assertNotIn(directive.get("rpc"), ("projects.reset", "projects.resume"))
        self.assertEqual(directive["rule_id"], "fast-unmatched-human")
        self.assertTrue(directive["wait_human"])
        self.assertEqual(self.policy().get("model_calls_total", 0), 0, "用户暂停不计预算")

    def test_wait_human_and_error_do_not_consume_model_calls(self):
        """只有推进类动作（rpc 非空）消耗 model_calls_total：wait_human / error 卡不消耗。"""
        handoff = self.decide(_view(status="done", phase="", current="", question_id="", options=[]))
        self.assertTrue(handoff["wait_human"])
        self.assertEqual(self.policy().get("model_calls_total", 0), 0)

        error = self.decide(_view(
            status="gate", phase="gate_machine", current="script", question_id="script",
            options=["根据建议修改"], pipeline={"check": "machine", "machine_repairs": 3, "current": "script"}))
        self.assertTrue(error.get("error"))
        self.assertEqual(self.policy().get("model_calls_total", 0), 0)

    def test_ceiling_is_fast_only(self):
        """refine 是人工门（不自动推进）：项目级上限只在 fast/Basic 生效。"""
        limit = g.load_project_model_call_limit()
        view = _view(status="drilling", phase="lock_wait", current="", question_id="track", options=[])
        project = {
            "id": PID, "brief": view.get("brief", ""), "status": view["status"],
            "messages": [], "events": [], "tasks": [], "mode": "refine",
            "progress": dict(view.get("progress") or {}),
            "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00",
        }
        project["progress"]["pipeline"] = dict(project["progress"].get("pipeline") or {})
        project["progress"]["pipeline"]["policy"] = {"counts": {}, "model_calls_total": limit + 5}
        db.write_project(project)
        g.write_mode(self.folder, "refine")
        directive = g.decide(db.read_project(PID), view, {})
        self.assertEqual(directive["rule_id"], "refine-intake-lock")
        self.assertIsNotNone(directive["rpc"])


if __name__ == "__main__":
    unittest.main()
