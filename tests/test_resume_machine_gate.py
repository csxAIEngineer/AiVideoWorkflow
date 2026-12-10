"""启动时重评被机器门拦下的旧项目：门修好后能过就推进，仍不过/人工停点/暂停则不动。

背景：修门只改"往后怎么判"，不回头重评已被拦下的项目，它们攥着修复前的旧"没过"状态干卡
（实测 4b7d1f1bc667 / 92270c485eac）。resume_machine_gate_projects 在启动时补那一跳。

安全边界（必须钉住）：
- 只重评机器门（check=machine）的写稿阶段 asset/storyboard/feed；
- script（语义审查）、人工停点、出片技术停点（generation_hold）、暂停/在跑 —— 一律不碰；
- 重评只读门，不调模型、不生图不出片；仍不过则原样不动。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, read_project, write_project
from end.server import resume_machine_gate_projects

PID = "a1b2c3d4e511"


def _gate_project(current="feed", check="machine", status="gate", question_id=None,
                  generation_hold=None, phase="gate_feed"):
    write_project({
        "id": PID, "brief": "测试要求", "messages": [{"role": "user", "content": "测试要求"}],
        "title": "测试", "status": status, "stage": "投喂", "error": None,
        "events": [], "tasks": [],
        "progress": {
            "percent": 60, "phase": phase, "message": "投喂机检没过",
            "lock_machine": True,
            "pipeline": {
                "current": current, "action": "wait", "passed": False,
                "check": check, "repair": "旧报错", "report": "旧报错",
                "repairs": 3, "accepted": ["script", "asset", "storyboard"],
                **({"generation_hold": generation_hold} if generation_hold else {}),
            },
            "question": {"id": question_id or current, "kind": "single",
                         "reply": "旧报错", "options": ["根据建议修改"], "cards": []},
        },
    })
    folder = project_dir(PID)
    (folder / "_内部_").mkdir(parents=True, exist_ok=True)
    (folder / "_内部_" / "feed.md").write_text("## 【封装单元 1/1】\n", encoding="utf-8")
    (folder / "spec.json").write_text(json.dumps({"title": "测试"}), encoding="utf-8")
    (folder / "locks.json").write_text(json.dumps({"model": "h3"}), encoding="utf-8")
    return folder


class ResumeMachineGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self.submits = []
        self._patches = [
            patch("end.server._lock_inputs",
                  side_effect=lambda p: (project_dir(p["id"]),
                                         {"model": "h3", "route": "happywan-45",
                                          "material_mode": "M1", "track": "1"})),
            patch("end.server.submit_agent_task",
                  side_effect=lambda task: self.submits.append((task.kind, task.project_id)) or True),
            patch("end.server.start_render_thread", side_effect=AssertionError("paid render")),
            patch("end.server._start_explicit_render", side_effect=AssertionError("paid render")),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            try:
                conn.close()
            except Exception:
                pass
        self.tmp.cleanup()

    def _resume(self, gate_passed):
        with patch("end.stage_runner.check_stage", return_value=(gate_passed, "" if gate_passed else "仍没过")):
            return resume_machine_gate_projects()

    def test_machine_gate_now_passes_advances_without_paid_render(self):
        _gate_project()
        started = self._resume(True)
        self.assertEqual(started, 1)
        saved = read_project(PID)
        self.assertEqual(saved["status"], "writing")
        self.assertEqual(self.submits, [("write", PID)])
        self.assertEqual(saved["progress"]["pipeline"]["current"], "seam")

    def test_machine_gate_still_fails_stays_untouched(self):
        _gate_project()
        started = self._resume(False)
        self.assertEqual(started, 0)
        saved = read_project(PID)
        self.assertEqual(saved["status"], "gate")
        self.assertEqual(self.submits, [])
        self.assertEqual(saved["progress"]["pipeline"]["repair"], "旧报错")

    def test_script_gate_is_not_auto_released(self):
        _gate_project(current="script")
        self.assertEqual(self._resume(True), 0)
        self.assertEqual(read_project(PID)["status"], "gate")
        self.assertEqual(self.submits, [])

    def test_non_machine_check_is_not_touched(self):
        # check 为空且 phase 不是写稿机器门（如语义/其它停点）→ 不认作机器门，不重评。
        _gate_project(check="", phase="gate_script")
        self.assertEqual(self._resume(True), 0)
        self.assertEqual(self.submits, [])

    def test_empty_check_but_machine_phase_is_re_evaluated(self):
        # 写任务流 gate_result 不打 check 标、只落 phase=gate_feed（实测 e7b78834d2da）。
        # 只认 check=="machine" 会漏掉它；phase 通道要能认出来并重评推进。
        _gate_project(check="")
        with patch("end.stage_runner.check_stage", return_value=(True, "")):
            started = resume_machine_gate_projects()
        self.assertEqual(started, 1)
        self.assertEqual(read_project(PID)["status"], "writing")
        self.assertEqual(self.submits, [("write", PID)])

    def test_generation_hold_is_not_touched(self):
        _gate_project(generation_hold="technical")
        self.assertEqual(self._resume(True), 0)
        self.assertEqual(self.submits, [])

    def test_human_question_is_not_touched(self):
        _gate_project(question_id="script_candidate")
        self.assertEqual(self._resume(True), 0)
        self.assertEqual(self.submits, [])

    def test_paused_project_is_not_touched(self):
        _gate_project(status="paused")
        self.assertEqual(self._resume(True), 0)
        self.assertEqual(self.submits, [])


if __name__ == "__main__":
    unittest.main()
