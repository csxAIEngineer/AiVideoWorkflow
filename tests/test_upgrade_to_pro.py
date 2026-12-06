"""projects.upgrade_to_pro 单向门（docs/basic-pro-ux.md §5）离线契约测试。

覆盖（P 级）：
- 5 条状态转移：fast→refine 成功 / refine→refine 幂等(already) / refine→fast 拒绝
  / 不存在项目 404 / 无权限(owner gate)
- 幂等：同 idempotency_key 两次只写一次盘、只记一次事件
- 迁移前后 canvas.json 与 spec.json 字节不变
- 迁移前 Basic 调 canvas.get 得 403；迁移后同一项目调 canvas.get 成功
- 迁移后既有 Basic RPC（projects.get）行为不变
- model_calls_total 迁移后仍在（审计事实不清零）

离线：offline_guard + 临时 SQLite，不接 PG、不调模型。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
import end.server as server
from end import gate_policy
from end.db import project_dir, read_project, write_project
from end.server import RpcError, rpc_call

PID = "a1b2c3d4e5f6"


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


class UpgradeBackend(unittest.TestCase):
    """临时 SQLite + 一个最小项目；子类共享 setUp/tearDown。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _write_project(self, mode="fast", model_calls_total=7):
        created = "2026-01-01T00:00:00+08:00"
        write_project({
            "id": PID,
            "brief": "一句话。",
            "messages": [],
            "title": "门控",
            "status": "done",
            "stage": "交付",
            "script": "剧本正文",
            "storyboard": "",
            "image_prompts": "",
            "error": None,
            "events": [{"at": created, "message": "正在想方向"}],
            "tasks": [],
            "progress": {
                "percent": 100,
                "phase": "done",
                "pipeline": {
                    "current": "feed",
                    "policy": {"model_calls_total": model_calls_total, "counts": {"feed": 3}},
                },
            },
            "model": "qwen3.8-flash",
            "template": "short-drama-director",
            "created_at": created,
            "started_at": created,
            "updated_at": created,
            "finished_at": None,
        })
        gate_policy.write_mode(project_dir(PID), mode)

    def _mode_sidecar(self):
        path = project_dir(PID) / "mode.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _migration_events(self):
        return [e for e in read_project(PID)["events"] if e.get("rule_id") == "upgrade-to-pro"]


class UpgradeStateMachineTest(UpgradeBackend):
    def test_fast_to_refine_succeeds(self):
        self._write_project("fast", model_calls_total=7)
        result = rpc_call("projects.upgrade_to_pro", {"id": PID})
        self.assertTrue(result["upgraded"])
        self.assertFalse(result["already"])
        self.assertEqual(result["mode"], "refine")
        self.assertEqual(result["tier"], "refine")
        self.assertIn("at", result)
        # mode.json 是唯一真源，且带审计字段。
        sidecar = self._mode_sidecar()
        self.assertEqual(sidecar["mode"], "refine")
        self.assertEqual(sidecar["upgraded_from"], "fast")
        self.assertIn("upgraded_at", sidecar)
        self.assertIn("request_id", sidecar)
        self.assertEqual(gate_policy.read_mode(project_dir(PID)), "refine")
        # 审计事件恰好一条。
        migrated = self._migration_events()
        self.assertEqual(len(migrated), 1)
        self.assertEqual(migrated[0]["message"], "模式迁移：快出 → 精修")
        self.assertEqual(migrated[0]["rpc"], "projects.upgrade_to_pro")
        # model_calls_total 延续不清零（审计事实）。
        policy = read_project(PID)["progress"]["pipeline"]["policy"]
        self.assertEqual(policy["model_calls_total"], 7)

    def test_refine_to_refine_is_idempotent_already(self):
        self._write_project("refine")
        result = rpc_call("projects.upgrade_to_pro", {"id": PID})
        self.assertFalse(result["upgraded"])
        self.assertTrue(result["already"])
        self.assertEqual(result["mode"], "refine")
        self.assertEqual(result["tier"], "refine")
        # 不追加审计事件。
        self.assertEqual(self._migration_events(), [])

    def test_refine_to_fast_rejected_409(self):
        self._write_project("refine")
        with self.assertRaises(RpcError) as caught:
            rpc_call("projects.upgrade_to_pro", {"id": PID, "mode": "fast"})
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(caught.exception.message, "精修不可退回快出")
        self.assertEqual(gate_policy.read_mode(project_dir(PID)), "refine")

    def test_missing_project_404(self):
        with self.assertRaises(RpcError) as caught:
            rpc_call("projects.upgrade_to_pro", {"id": PID})
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(caught.exception.message, "没有这个项目")

    def test_non_owner_404(self):
        self._write_project("fast")
        with patch.object(server, "_auth_active", return_value=True), \
             patch.object(server, "auth_mode", return_value="require"), \
             patch.object(server, "_current_session", return_value={"id": 9, "username": "u9"}), \
             patch("end.pg_store.project_owner", return_value=7):
            with self.assertRaises(RpcError) as caught:
                rpc_call("projects.upgrade_to_pro", {"id": PID})
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(caught.exception.message, "没有这个项目")
        self.assertEqual(gate_policy.read_mode(project_dir(PID)), "fast")


class UpgradeIdempotencyTest(UpgradeBackend):
    def test_same_idempotency_key_writes_once(self):
        self._write_project("fast")
        first = rpc_call("projects.upgrade_to_pro", {"id": PID, "idempotency_key": "client-uuid-1"})
        self.assertTrue(first["upgraded"])
        sidecar = self._mode_sidecar()
        self.assertEqual(sidecar["request_id"], "client-uuid-1")
        first_bytes = (project_dir(PID) / "mode.json").read_bytes()

        second = rpc_call("projects.upgrade_to_pro", {"id": PID, "idempotency_key": "client-uuid-1"})
        self.assertFalse(second["upgraded"])
        self.assertTrue(second["already"])
        self.assertEqual(second["at"], first["at"])
        # 只记一次事件、只写一次盘（mode.json 字节不变）。
        self.assertEqual(len(self._migration_events()), 1)
        self.assertEqual((project_dir(PID) / "mode.json").read_bytes(), first_bytes)


class UpgradeDoesNotTouchCanvasOrSpecTest(UpgradeBackend):
    def test_canvas_and_spec_bytes_unchanged(self):
        self._write_project("fast")
        folder = project_dir(PID)
        folder.mkdir(parents=True, exist_ok=True)
        spec_text = json.dumps(
            {"script": "剧本正文", "assets": [{"id": "图1", "prompt": "资产"}], "shots": [{"id": "S01", "prompt": "镜头"}]},
            ensure_ascii=False, indent=2,
        ) + "\n"
        canvas_text = json.dumps(
            {"nodes": {"script:1": {"id": "script:1", "kind": "script", "text": "旧", "revision": 1,
                                    "provenance": {}, "status": "draft", "params": {"spec_ref": "script"}}},
             "history": [], "next_seq": 2},
            ensure_ascii=False, indent=2,
        )
        (folder / "spec.json").write_text(spec_text, encoding="utf-8")
        (folder / "canvas.json").write_text(canvas_text, encoding="utf-8")
        spec_before = (folder / "spec.json").read_bytes()
        canvas_before = (folder / "canvas.json").read_bytes()

        rpc_call("projects.upgrade_to_pro", {"id": PID})

        self.assertEqual((folder / "spec.json").read_bytes(), spec_before)
        self.assertEqual((folder / "canvas.json").read_bytes(), canvas_before)


class UpgradeUnlocksProRpcTest(UpgradeBackend):
    def _write_spec(self):
        folder = project_dir(PID)
        folder.mkdir(parents=True, exist_ok=True)
        spec = {"script": "剧本正文", "assets": [{"id": "图1", "prompt": "资产"}], "shots": [{"id": "S01", "prompt": "镜头"}]}
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    def test_basic_canvas_get_denied_then_allowed_after_upgrade(self):
        self._write_project("fast")
        self._write_spec()
        with self.assertRaises(RpcError) as caught:
            rpc_call("canvas.get", {"id": PID})
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(caught.exception.message, "当前是快出版本，不支持精修接口")

        rpc_call("projects.upgrade_to_pro", {"id": PID})
        graph = rpc_call("canvas.get", {"id": PID})
        self.assertIn("nodes", graph)
        self.assertEqual(len(graph["nodes"]), 3)

    def test_basic_project_get_unchanged_after_upgrade(self):
        self._write_project("fast")
        before = rpc_call("projects.get", {"id": PID})
        self.assertEqual(before["mode"], "fast")

        rpc_call("projects.upgrade_to_pro", {"id": PID})

        after = rpc_call("projects.get", {"id": PID})
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["brief"], before["brief"])
        self.assertEqual(after["mode"], "refine")


if __name__ == "__main__":
    unittest.main()
