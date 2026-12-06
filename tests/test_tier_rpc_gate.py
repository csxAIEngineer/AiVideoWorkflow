"""tier 门控在统一路由处拦一次，不在每个 handler 里手写（acceptance §3.7 B4/T5）。

覆盖：
- B4：Basic 调 5 个 Pro RPC 被语义拒绝（403，不是 -32601）。
- T5b：gated_rpcs() 全部已注册；42 个既有方法不在门控集里（不被误伤）。
- P6：_follow_auto_gate 落点——Pro 剧情越权升级回剧本门，Basic 绝不升级。
- P5：canvas.patch 空脏集不重跑不计费；script 节点映射到既有 rerun_from("script")。
离线：offline_guard + 临时 SQLite，不接 PG、不调模型。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, read_project, write_project
from end import gate_policy, tier
from end.server import METHODS, RpcError, _follow_auto_gate, rpc_call

PID = "a1b2c3d4e5f6"
PRO_RPCS = (
    "canvas.get",
    "canvas.patch",
    "canvas.revert",
    "script_authority.get",
    "script_authority.escalate",
)


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall


class _ProjectBackend(unittest.TestCase):
    """临时 SQLite + 一个最小项目；子类共享 setUp/tearDown。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()
        self._write_project("refine")

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _write_project(self, mode):
        created = "2026-01-01T00:00:00+08:00"
        write_project({
            "id": PID,
            "brief": "一句话。",
            "messages": [],
            "title": "门控",
            "status": "gate",
            "stage": "剧本",
            "script": "",
            "storyboard": "",
            "image_prompts": "",
            "error": None,
            "events": [],
            "tasks": [],
            "progress": {
                "percent": 30,
                "phase": "gate_script",
                "pipeline": {"current": "script", "action": "wait", "passed": False},
            },
            "model": "qwen3.8-flash",
            "template": "short-drama-director",
            "created_at": created,
            "started_at": created,
            "updated_at": created,
            "finished_at": None,
        })
        gate_policy.write_mode(project_dir(PID), mode)


class TierRpcGateTest(_ProjectBackend):
    def test_basic_calling_pro_rpc_denied_403(self):
        self._write_project("fast")
        for method in PRO_RPCS:
            with self.subTest(method=method):
                with self.assertRaises(RpcError) as caught:
                    rpc_call(method, {"id": PID})
                self.assertEqual(caught.exception.code, 403, method)
                self.assertNotEqual(caught.exception.code, -32601, method)
                self.assertIn("快出版本", caught.exception.message)

    def test_pro_calling_pro_rpc_allowed(self):
        # 默认 refine（未写 mode.json）即 Pro：handler 真跑通或到预期业务错误，不是 403。
        self._write_project("refine")
        # canvas.get / script_authority.get 真跑通（空画布 / 未确认版本）。
        graph = rpc_call("canvas.get", {"id": PID})
        self.assertEqual(set(graph), {"nodes", "history", "next_seq", "groups"})
        self.assertIsNone(rpc_call("script_authority.get", {"id": PID}))
        # 缺少必填参数的三个写接口走到业务错误（400），不是 403。
        for method, missing in (
            ("canvas.patch", "node_id"),
            ("canvas.revert", "node_id"),
            ("script_authority.escalate", "text"),
        ):
            with self.subTest(method=method):
                with self.assertRaises(RpcError) as caught:
                    rpc_call(method, {"id": PID})
                self.assertNotEqual(caught.exception.code, 403, method)
                self.assertEqual(caught.exception.code, 400, method)
                self.assertIn(missing, caught.exception.message)

    def test_all_legacy_methods_default_to_basic(self):
        gated = tier.gated_rpcs()
        self.assertEqual(gated, set(PRO_RPCS))
        legacy = set(METHODS) - set(PRO_RPCS)
        self.assertTrue(legacy.isdisjoint(gated), "既有方法不能被门控集误伤")
        self.assertEqual(len(legacy), len(METHODS) - 5)

    def test_every_gated_rpc_registered(self):
        self.assertTrue(tier.gated_rpcs() <= set(METHODS))


class CanvasPatchDirtySetTest(_ProjectBackend):
    def test_canvas_patch_noop_does_not_rerun(self):
        from end import canvas as canvas_mod

        folder = project_dir(PID)
        canvas = canvas_mod.load_canvas(folder)
        node = canvas_mod.new_node(canvas, "script", "v1")
        canvas_mod.save_canvas(folder, canvas)

        with patch("end.rerun.rerun_from") as rerun, patch("end.server.save_project_content") as save:
            result = rpc_call("canvas.patch", {"id": PID, "node_id": node["id"], "text": "v1"})

        self.assertFalse(result["changed"])
        self.assertEqual(result["dirty"], [])
        self.assertIsNone(result["rerun"])
        rerun.assert_not_called()
        save.assert_not_called()

    def test_canvas_patch_script_node_maps_to_script_rerun(self):
        from end import canvas as canvas_mod

        folder = project_dir(PID)
        canvas = canvas_mod.load_canvas(folder)
        node = canvas_mod.new_node(canvas, "script", "v1")
        canvas_mod.save_canvas(folder, canvas)

        with patch("end.rerun.rerun_from") as rerun, patch("end.server.save_project_content") as save:
            result = rpc_call("canvas.patch", {"id": PID, "node_id": node["id"], "text": "v2"})

        self.assertTrue(result["changed"])
        self.assertEqual(result["dirty"], ["asset", "feed", "storyboard"])
        self.assertEqual(result["rerun"], "script")
        self.assertEqual(result["revision"], 1)
        save.assert_called_once_with(PID, {"script": "v2"})
        rerun.assert_called_once_with(PID, "script")


class CanvasSeedTest(_ProjectBackend):
    """真实形状 spec → canvas.get 物化 + asset/shot patch 接回 rerun_from(target_id)。"""

    def _write_spec(self, spec):
        folder = project_dir(PID)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    def test_canvas_get_seeds_real_project(self):
        self._write_spec({
            "script": "剧本正文",
            "assets": [
                {"id": "图1", "title": "角色A", "prompt": "资产一"},
                {"id": "图2", "title": "角色B", "prompt": "资产二"},
            ],
            "shots": [
                {"id": "S01", "prompt": "镜头一", "duration": 5, "images": ["图1"]},
                {"id": "S02", "prompt": "镜头二", "duration": 5, "images": ["图2"]},
            ],
        })

        graph = rpc_call("canvas.get", {"id": PID})
        self.assertEqual(len(graph["nodes"]), 5)
        refs = {n["params"]["spec_ref"] for n in graph["nodes"].values()}
        self.assertEqual(refs, {"script", "图1", "图2", "S01", "S02"})

        # 幂等：再 get 一次不重复建节点
        again = rpc_call("canvas.get", {"id": PID})
        self.assertEqual(len(again["nodes"]), 5)

    def test_canvas_patch_asset_reruns_with_target_id(self):
        from end import canvas as canvas_mod

        folder = project_dir(PID)
        canvas = canvas_mod.load_canvas(folder)
        node = canvas_mod.new_node(canvas, "asset", "资产旧", params={"spec_ref": "图1"})
        canvas_mod.save_canvas(folder, canvas)

        with patch("end.rerun.rerun_from") as rerun, patch("end.server.save_project_content") as save:
            result = rpc_call("canvas.patch", {"id": PID, "node_id": node["id"], "text": "资产新"})

        self.assertTrue(result["changed"])
        self.assertEqual(result["rerun"], "asset")
        self.assertEqual(result["dirty"], ["image"])
        save.assert_called_once_with(PID, {"assets": [{"id": "图1", "prompt": "资产新"}]})
        rerun.assert_called_once_with(PID, "asset", target_id="图1")

    def test_canvas_patch_shot_reruns_with_target_id(self):
        from end import canvas as canvas_mod

        folder = project_dir(PID)
        canvas = canvas_mod.load_canvas(folder)
        node = canvas_mod.new_node(canvas, "shot", "镜头旧", params={"spec_ref": "S01"})
        canvas_mod.save_canvas(folder, canvas)

        with patch("end.rerun.rerun_from") as rerun, patch("end.server.save_project_content") as save:
            result = rpc_call("canvas.patch", {"id": PID, "node_id": node["id"], "text": "镜头新"})

        self.assertTrue(result["changed"])
        self.assertEqual(result["rerun"], "shot")
        self.assertEqual(result["dirty"], ["clip"])
        save.assert_called_once_with(PID, {"shots": [{"id": "S01", "prompt": "镜头新"}]})
        rerun.assert_called_once_with(PID, "shot", target_id="S01")

    def test_canvas_patch_survives_rerun_conflict(self):
        from end import canvas as canvas_mod

        folder = project_dir(PID)
        canvas = canvas_mod.load_canvas(folder)
        node = canvas_mod.new_node(canvas, "shot", "镜头旧", params={"spec_ref": "S01"})
        canvas_mod.save_canvas(folder, canvas)

        with patch("end.rerun.rerun_from", side_effect=RuntimeError("正在跑，等这一轮结束再改")), \
             patch("end.server.save_project_content") as save:
            result = rpc_call("canvas.patch", {"id": PID, "node_id": node["id"], "text": "镜头新"})

        # 画布 patch 成功，重跑没起来：返回 200 并如实带 rerun_error，画布 patch 不丢
        self.assertTrue(result["changed"])
        self.assertEqual(result["rerun"], "shot")
        self.assertEqual(result["rerun_error"], "正在跑，等这一轮结束再改")
        save.assert_called_once()
        reloaded = canvas_mod.load_canvas(folder)
        self.assertEqual(reloaded["nodes"][node["id"]]["text"], "镜头新")


def _gate_outcome(current="storyboard", report="", check="machine"):
    return {
        "terminal": "gate",
        "status": "gate",
        "stage": "分镜门",
        "progress": {
            "percent": 62,
            "phase": "gate_storyboard",
            "pipeline": {
                "current": current,
                "accepted": ["script"],
                "action": "write",
                "passed": False,
                "report": report,
                "check": check,
                "repairs": 0,
                "auto_retries": 0,
            },
            "question": {"id": "storyboard", "kind": "single", "reply": "x", "options": ["根据建议修改"], "cards": []},
        },
        "message": {"role": "assistant", "content": "x", "options": ["根据建议修改"], "choice_kind": "single", "cards": []},
    }


class P6RoutingTest(_ProjectBackend):
    def test_pro_script_owner_escalates_to_script_gate(self):
        project = read_project(PID)
        project["mode"] = "refine"
        outcome = _gate_outcome("storyboard", "台词原文缺失，剧本被改写")
        folder = project_dir(PID)

        result = _follow_auto_gate(project, folder, {}, outcome)

        self.assertIsNone(result, "升级即停门，不继续自动链")
        self.assertEqual(outcome["progress"]["pipeline"]["current"], "script")
        self.assertEqual(outcome["progress"]["pipeline"]["action"], "wait")
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertIn("剧情权升级", outcome["progress"]["pipeline"]["report"])
        self.assertEqual(outcome["stage"], "剧本门")
        self.assertEqual(outcome["progress"]["phase"], "gate_script")

    def test_basic_script_owner_keeps_in_place_repair(self):
        project = read_project(PID)
        project["mode"] = "fast"
        outcome = _gate_outcome("storyboard", "台词原文缺失，剧本被改写")
        folder = project_dir(PID)

        with patch("end.server._mark_writing", return_value={"kept": "in-place"}) as mark:
            result = _follow_auto_gate(project, folder, {}, outcome)

        self.assertEqual(result, {"kept": "in-place"}, "Basic 维持既有就地返修，不停门")
        self.assertEqual(outcome["progress"]["pipeline"]["current"], "storyboard", "Basic 不升级回剧本门")
        mark.assert_called_once()


if __name__ == "__main__":
    unittest.main()
