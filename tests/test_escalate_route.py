# -*- coding: utf-8 -*-
"""``escalate`` 退回 P3 之后那条**自动续跑**的契约（本轮唯一新增的路径）。

上一轮已经把「退回」与「销账」接上了：``end/render_loop.py:record_packing_escalate`` 落
``run_state.packing_escalate``，出片链在提交之前 raise（``run_local_pipeline``），
``end/server.py:_hold_technical`` 把项目写成 ``current=storyboard`` / ``action=wait``，
``end/stage_runner.py`` 在分镜过机检时 ``clear_packing_escalate`` 销账。
**缺的就是中间那一跳**：改完之后项目停在 ``action=wait``，要人再点一次才往下走。

这一文件钉住补上那一跳之后的六件事：

① **自动接着跑，且没有第二次提交** —— 自动续跑只排 1 个 ``write`` task；
   出片那一步永远不自动（``start_render_thread`` / ``_start_explicit_render`` 一次都不许被碰到，
   已计费的 POST 不重试是既有纪律）。
② **预算从路线包读**（``packing.max_repair`` 按 fast/refine 分档），用满就停并说明是哪个键给的数。
③ **失败集合变了 / 同一批原样回来 → 不自动**（自动再跑只会绕圈）。
④ **用户显式暂停 → 不自动**；**人工已经改过分镜 → 不自动**（不盖手改）。
⑤ **每次自动都留痕**：``run_state.packing_escalate_auto.trail`` 一次一条，
   带谁触发的 / 第几次 / 依据哪几条失败 / 上限从哪个键读来 / 后来销账没有。
⑥ **老项目逐字不变**：没有退回记录时不写盘、不排队、闸门文案与状态一字不动。

外加第 3 件事：段缝那一环（``Agents/workers/seam.py``）带上路线身份之后，收参考图的那扇窗
与不带身份时**算出来的数不同** —— 证明它读的是包，不是默认包那一个常数。

纯本地：不起模型、不联网、不出片。

    .venv-test/bin/python -m pytest tests/test_escalate_route.py -q -o addopts= -p no:warnings
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, read_project, write_project
from end.render_loop import (
    load_run_state,
    pending_packing_escalate,
    record_packing_escalate,
    save_run_state,
)
from end.stage_runner import (
    ESCALATE_AUTO_KEY,
    escalate_auto_arm,
    escalate_auto_budget,
    escalate_auto_manual_edit,
    escalate_auto_state,
)
from tests.test_script_accept import _OfflineTextClient

PID = "a1b2c3d4e511"
_CREATED = "2026-01-01T00:00:00+08:00"
# 一镜 40 秒：wan3-30 的单段上限 30s 装不下，封装层无处下刀 → L4 退回 P3 分镜。
_BOARD = "## S01\n她进门。 时长：40秒\n"


def _handoff(shots=("S01",), span=40.0, unit_max=30):
    """``packing_handoff`` 那一格升级交接（字段形状照 ``end/render_loop.packing_handoff``）。"""
    return {
        "kind": "packing_escalate",
        "outcome": "escalate",
        "owner": "storyboard",
        "escalate_to": "storyboard",
        "pack_id": "wan3-30",
        "repairs_used": 3,
        "budget": 3,
        "codes": ["PACK-DUR-01"],
        "brief": "单元划分退回 P3 分镜",
        "failures": [{
            "owner": "storyboard", "code": "PACK-DUR-01", "scope": "+".join(shots),
            "message": "镜头 %s 跨度 %ss 超过单段上限" % ("/".join(shots), span),
            "fix_hint": "把镜头 %s 拆成两段" % "/".join(shots),
        }],
        "escalate_items": [{
            "code": "PACK-DUR-01", "scope": "+".join(shots), "shots": list(shots),
            "span_seconds": span, "unit_max": unit_max,
            "suggest_parts": 2, "fix_hint": "把镜头 %s 拆成两段" % "/".join(shots),
        }],
    }


def _decision(route):
    """``packing_escalate_block`` 抛出来的那份 decision（``end/server.py`` 收到的形状）。"""
    return {
        "ok": False,
        "status": "paused",
        "owner": (route.get("return_to") or {}).get("stage") or "storyboard",
        "reason": route.get("reason") or "",
        "technical": True,
        "packing_escalate": route,
        "failures": route.get("failures") or [],
    }


class _Fixture(unittest.TestCase):
    """真队列 + 假 writer：与 ``tests/test_script_accept.HumanReleaseWorkerTest`` 同一套隔离。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()

        import end.server as server

        self.server = server
        self.submits = []
        self.renders = []
        self.calls = []
        real_submit = server.submit_agent_task

        def submit(task):
            self.submits.append((task.kind, task.project_id))
            return real_submit(task)

        def paid_render(*_args, **_kwargs):
            self.renders.append("render")
            raise AssertionError("自动续跑不许发出片提交")

        self._patches = [
            patch("subprocess.Popen", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client._spawn", side_effect=AssertionError("offline: no process")),
            patch("end.ai_client.call", side_effect=AssertionError("offline: no rpc")),
            patch("end.ai_client.ask_text", side_effect=AssertionError("offline: no model")),
            patch("end.server.start_render_thread", side_effect=paid_render),
            patch("end.server._start_explicit_render", side_effect=paid_render),
            patch("end.server.load_skill_pack", return_value="pack"),
            patch("end.server.template_policy", return_value=None),
            patch("end.server.normalize_model", side_effect=lambda value: value or "fake-model"),
            patch("end.server.model_label", side_effect=lambda value: "fake"),
            patch("end.server.normalize_template", side_effect=lambda value: value or "t"),
            patch("end.server.template_label", side_effect=lambda value: "fake"),
            patch("end.stage_runner.check_feed", return_value=(0, "PASSED")),
            patch("end.stage_runner.check_stage", return_value=(True, "")),
        ]
        for item in self._patches:
            item.start()
        self._patches.append(patch("end.server.submit_agent_task", side_effect=submit))
        self._patches[-1].start()
        self._model = patch("end.server.call_deepseek", side_effect=self._writer)
        self._write = patch("end.ai_client.write", side_effect=self._writer)
        self._model.start()
        self._write.start()
        from tests import offline_guard

        offline_guard.install()
        self._bridge = True
        # 桥接把 critic 交给真实 complete_text→invoke_text→responses_client（读 .env
        # 真实 key 建 httpx 客户端触网）。offline_guard 把该边界 fail-closed；这里再按
        # tests/test_script_accept 先例注入确定性 accept 文本客户端，让自动续跑的审查/
        # 返修语义链照常走完，而不是走守卫的 revise-note 降级出口。后启动的 patch 优先，
        # tearDown 先停它再 uninstall（LIFO）。
        self._critic = patch("AI.qwen_api.graph.responses_client", return_value=_OfflineTextClient())
        self._critic.start()
        self.folder = self._project()

    def tearDown(self):
        from end.server import agent_queue

        if getattr(self, "_critic", None) is not None:
            self._critic.stop()
        if getattr(self, "_bridge", False):
            from tests import offline_guard

            offline_guard.uninstall()
        agent_queue().stop()
        # ``_GATES`` / ``_STOP_EVENTS`` 是进程级的，而这一文件的每个用例都复用同一个 id：
        # 上一个用例 ``mark_user_pause`` 留下的暂停闸门会把下一个用例的自动续跑判成"已停"。
        from end.render_loop import forget_project

        forget_project(PID)
        for item in reversed(self._patches):
            item.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _writer(self, brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None):
        self.calls.append(brief)
        if "任务：分镜衔接" in brief or "阶段：seam" in brief:
            return {"seam_ledger": {"entries": []}}
        if "任务：提示词封装" in brief or "sd-feed-engine/" in brief:
            return {"feed": "## 【封装单元 1/1】\n投喂正文"}
        if "任务：分镜" in brief or "sd-storyboard-engine/" in brief:
            return {"storyboard": "## S01\n她进门。\n## S02\n她抬手。", "previs": ""}
        return {"image_prompts": "#### 图1\n小茶瓶\n", "assets": []}

    def _project(self, phase="prompts_ready", status="done", extra_pipeline=None):
        pipeline = {
            "only": "",
            "accepted": ["script", "asset", "storyboard", "feed", "seam"],
            "current": "seam",
            "action": "finish",
            "passed": True,
            "report": "",
            "check": "",
        }
        pipeline.update(extra_pipeline or {})
        write_project({
            "id": PID,
            "brief": "取出小茶瓶。",
            "messages": [],
            "title": "退回自动续跑",
            "status": status,
            "stage": "",
            "script": "正式原稿。她进门。",
            "storyboard": "## S01",
            "image_prompts": "#### 图1",
            "error": None,
            "events": [],
            "tasks": [],
            "progress": {
                "percent": 100,
                "phase": phase,
                "message": "提示词已就绪",
                "lock_machine": True,
                "pipeline": pipeline,
            },
            "model": "fake-model",
            "template": "short-drama-director",
            "created_at": _CREATED,
            "started_at": _CREATED,
            "updated_at": _CREATED,
            "finished_at": None,
        })
        folder = project_dir(PID)
        internal = folder / "_内部_"
        internal.mkdir(parents=True, exist_ok=True)
        (internal / "剧本.md").write_text("正式原稿。她进门。\n", encoding="utf-8")
        (internal / "分镜.md").write_text(_BOARD, encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps({
            "script": "正式原稿。她进门。",
            "storyboard": _BOARD,
            "image_prompts": "#### 图1\n小茶瓶\n",
            "feed": "## 【封装单元 1/1】\n她进门。",
            "assets": [],
            "shots": [],
        }, ensure_ascii=False), encoding="utf-8")
        from end.locks import read_locks, write_locks

        locks = read_locks(folder)
        locks["model"] = "h3"                       # 旧锁值 → wan3-30 那条包
        write_locks(folder, locks)
        return folder

    # ------------------------------------------------------------------ 落点调用
    def _escalate(self, handoff=None):
        """出片链 raise 之前那一步：落退回记录，返回 ``_hold_technical`` 收到的 decision。"""
        route = record_packing_escalate(self.folder, handoff or _handoff())
        return _decision(route)

    def _hold(self, decision):
        return self.server._hold_technical(read_project(PID), decision)

    def _wait(self, seconds=30):
        from end.server import agent_queue

        return agent_queue().wait_until_idle(seconds)

    def _ledger(self):
        return escalate_auto_state(self.folder)

    def _state(self):
        return load_run_state(self.folder)


class AutoResumeFlowTest(_Fixture):
    """① 与 ⑤：退回之后自动接着跑，只排一个 write task，每一次都留痕。"""

    def test_escalate_hold_auto_chains_with_one_write_task_and_no_render(self):
        decision = self._escalate()
        self._hold(decision)
        self.assertTrue(self._wait(), "自动续跑没有把这一轮跑起来")

        # 排队安全：自动续跑只排了 1 个 write task；出片提交一次都没有（0 次，不是 1 次重试）。
        self.assertEqual([kind for kind, _ in self.submits], ["write"], self.submits)
        self.assertEqual(self.renders, [])
        # 分镜那一轮**真的带账重跑了**：自动这条路径与人工那条共用 _produce_with_worker，
        # 账走 run_storyboard_loop(escalate=...)，所以首写简报里就有"哪一镜、装不进多少秒"。
        joined = "\n".join(self.calls)
        self.assertIn("退回 P3 分镜 的账", joined)
        self.assertIn("S01", joined)

        saved = read_project(PID)
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")
        pipeline = saved["progress"]["pipeline"]
        self.assertNotEqual(pipeline.get("action"), "wait")     # 不再停在"等人再点一次"
        self.assertNotIn("generation_hold", pipeline)           # 技术停点跟着这一轮撤掉了
        self.assertNotIn("escalate_auto", pipeline)             # 跑完就把这一轮的标记摘掉
        self.assertEqual(pending_packing_escalate(self.folder), {}, "退回记录没销账")

        row = self._ledger()
        self.assertEqual(int(row.get("used") or 0), 1)
        self.assertEqual([item["seq"] for item in row["trail"]], [1])

    def test_each_auto_resume_leaves_who_and_which_round_and_which_failures(self):
        decision = self._escalate()
        self._hold(decision)
        self.assertTrue(self._wait())

        row = self._ledger()
        self.assertEqual(row["budget_key"], "packing.max_repair.refine")
        self.assertEqual(int(row["budget"]), 3)
        entry = row["trail"][0]
        self.assertEqual(entry["by"], "packing_escalate_auto")          # 谁触发的
        self.assertEqual(entry["trigger"], "packing_escalate_hold")
        self.assertEqual(int(entry["seq"]), 1)                           # 第几次
        self.assertEqual(entry["stage"], "storyboard")
        self.assertEqual(entry["phase"], "P3")
        self.assertEqual([item["shots"] for item in entry["basis"]], [["S01"]])   # 依据哪几条失败
        self.assertEqual(entry["basis"][0]["code"], "PACK-DUR-01")
        self.assertTrue(entry.get("cleared_at"), "销账没有回到同一痕上")
        self.assertEqual(row["cleared"]["by"], "分镜已过机检，退回记录销账")
        self.assertTrue(entry.get("at"))

    def test_the_same_failure_set_is_never_queued_twice(self):
        """最危险的失败模式：自动续跑触发第二次提交。同一条账重复上报只许排一轮。"""
        decision = self._escalate()
        self._hold(decision)
        self.assertTrue(self._wait())
        before = [kind for kind, _ in self.submits]

        # 同一批失败又来一次（用户又点了一次出片，账原样回来）：不再排第二个 task。
        self._hold(self._escalate())
        self.assertEqual([kind for kind, _ in self.submits], before)
        self.assertEqual(self.renders, [])
        row = self._ledger()
        self.assertEqual(row["stop"]["reason"], "failures_repeated")
        self.assertEqual(int(row["used"]), 1, "被挡住的一轮不许烧预算")


class AutoResumeBudgetTest(_Fixture):
    """②：次数上限从路线包读，用满就停并把键名说清楚。"""

    def test_budget_numbers_come_from_the_route_pack(self):
        from end import gate_policy

        self.assertEqual(escalate_auto_budget(self.folder, {"model": "h3"}),
                         (3, "packing.max_repair.refine"))
        gate_policy.write_mode(self.folder, "fast")
        self.assertEqual(escalate_auto_budget(self.folder, {"model": "h3"}),
                         (1, "packing.max_repair.fast"))

    def test_refine_lane_allows_three_auto_rounds_and_stops_on_the_fourth(self):
        for seq in range(1, 4):
            plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"},
                                     _decision(record_packing_escalate(self.folder, _handoff()))["packing_escalate"]
                                     | {"basis_fingerprint": ""})
            self.assertTrue(plan["auto"], plan)
            self.assertEqual(int(plan["seq"]), seq)
            # 每一轮之间当作"人工接手过一次"：只清判据，不清 used。
            row = self._ledger()
            row["basis_fingerprint"] = ""
            state = self._state()
            state[ESCALATE_AUTO_KEY] = row
            save_run_state(self.folder, state)
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"},
                                 _decision(record_packing_escalate(self.folder, _handoff()))["packing_escalate"])
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "budget_exhausted")
        self.assertIn("packing.max_repair.refine", plan["text"])
        self.assertIn("3", plan["text"])
        self.assertEqual(int(self._ledger()["used"]), 3)

    def test_fast_lane_budget_is_one_and_the_second_round_stops(self):
        from end import gate_policy

        gate_policy.write_mode(self.folder, "fast")
        route = record_packing_escalate(self.folder, _handoff())
        self.assertTrue(escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"}, route)["auto"])
        row = self._ledger()
        row["basis_fingerprint"] = ""                       # 人工接手过一次，判据重置
        state = self._state()
        state[ESCALATE_AUTO_KEY] = row
        save_run_state(self.folder, state)
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"},
                                 record_packing_escalate(self.folder, _handoff()))
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "budget_exhausted")
        self.assertIn("packing.max_repair.fast", plan["text"])


class AutoResumeRefusalTest(_Fixture):
    """③④：三种"不许自动"，每一种都留在人工确认，且不改项目状态、不排队。"""

    def _assert_held(self, plan):
        self.assertFalse(plan["auto"], plan)
        self.assertEqual(self.submits, [])
        self.assertEqual(self.renders, [])
        saved = read_project(PID)
        self.assertEqual(saved["status"], "gate")
        self.assertEqual((saved["progress"].get("pipeline") or {}).get("action"), "wait")

    def test_changed_failure_set_does_not_auto_resume(self):
        first = self._escalate()                            # S01 超上限
        self._hold(first)
        self.assertTrue(self._wait())
        # 第二轮报的是**新的**问题（换了一镜）：上一轮没修对，自动再跑只会绕圈。
        again = self._escalate(_handoff(shots=("S02",), span=50.0))
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"},
                                 again["packing_escalate"])
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "failures_changed")
        self.assertIn("新的", plan["text"])
        self.assertEqual(int(self._ledger()["used"]), 1, "被挡住的一轮不许烧预算")

    def test_explicit_user_pause_does_not_auto_resume(self):
        from end.render_loop import mark_user_pause

        decision = self._escalate()
        mark_user_pause(self.folder, PID, "已暂停")
        self._hold(decision)
        saved = read_project(PID)
        self.assertNotEqual(saved["status"], "writing")
        self.assertEqual([kind for kind, _ in self.submits], [], self.submits)
        row = self._ledger()
        self.assertEqual(row["stop"]["reason"], "paused")
        self.assertEqual(int(row.get("used") or 0), 0)

    def test_pause_taken_after_the_record_still_blocks_the_auto_round(self):
        # ``record_packing_escalate`` 自己挂的那个 pause 不算"用户暂停"，用户暂停才算。
        decision = self._escalate()
        state = self._state()
        state["paused_by"] = "packing_escalate"
        save_run_state(self.folder, state)
        self.assertTrue(escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"},
                                          decision["packing_escalate"])["auto"])
        route = record_packing_escalate(self.folder, _handoff(shots=("S03",)))
        state = self._state()
        state["paused_by"] = "user"                         # 顺序要紧：record 会把这格改回去
        save_run_state(self.folder, state)
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"}, route)
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "paused")
        self.assertEqual(self._ledger()["stop"]["reason"], "paused")

    def test_manual_board_edit_does_not_auto_resume(self):
        decision = self._escalate()
        escalate_auto_manual_edit(self.folder, "storyboard")
        self._hold(decision)
        self._wait()
        self.assertEqual(self.submits, [], "人工改过的稿子不许被自动轮盖掉")
        self.assertEqual(self._ledger()["stop"]["reason"], "manual_edit")

    def test_board_changed_outside_the_pipeline_does_not_auto_resume(self):
        """没有保存入口的手改（直接动文件）也认：靠稿子指纹，不靠时间戳。"""
        route = record_packing_escalate(self.folder, _handoff())
        row = {"used": 1, "basis_fingerprint": route["fingerprint"], "board_stamp": "0" * 16}
        state = self._state()
        state[ESCALATE_AUTO_KEY] = row
        save_run_state(self.folder, state)
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"}, route)
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "manual_edit")


class LegacyBehaviourTest(_Fixture):
    """⑥：没有退回记录的项目，闸门那一步必须与改前逐字相同。"""

    def test_technical_hold_without_an_escalate_record_is_unchanged(self):
        before = json.dumps(self._state(), ensure_ascii=False, sort_keys=True)
        decision = {"ok": False, "status": "paused", "owner": "feed", "technical": True,
                    "reason": "提示词文件缺了一段"}
        self._hold(decision)
        self.assertEqual(self.submits, [], "老路径不许被自动续跑多排一个 task")
        self.assertEqual(self.renders, [])
        saved = read_project(PID)
        self.assertEqual(saved["status"], "gate")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(pipeline["action"], "wait")
        self.assertEqual(pipeline["generation_hold"], "technical")
        self.assertEqual(pipeline["current"], "feed")
        self.assertEqual(
            json.dumps(self._state(), ensure_ascii=False, sort_keys=True), before,
            "没有退回记录时不该写 run_state",
        )

    def test_arm_without_a_pending_record_writes_nothing(self):
        plan = escalate_auto_arm(read_project(PID), self.folder, {"model": "h3"}, {})
        self.assertFalse(plan["auto"])
        self.assertEqual(plan["reason"], "no_route")
        self.assertEqual(self._ledger(), {})
        self.assertNotIn(ESCALATE_AUTO_KEY, self._state())
        self.assertEqual(escalate_auto_manual_edit(self.folder, "storyboard"), {})


class SeamRouteIdentityTest(unittest.TestCase):
    """⑦：段缝那一环过去没有身份，收参考图的窗是按**默认包**算的。

    ``Agents/workers/seam.py`` 那三处（骨架折叠 / 生成折分 / 写回单元字段）过去只吃
    ``state["model"]``（一个 LLM 模型名，不是路线锁值），于是走的是
    ``reference_quota(None)`` 那条显式降级出口 —— ``end/intake.MAX_MATERIALS`` = 8，
    与默认包 wan3-30 的 ``ui.ref_slots.image`` 同值。也就是说 happywan-45（交付位 20）
    的项目在段缝这一环一直按 8 在收。这里把 locks 一路传下去，同一份输入两种算出的窗。
    """

    def _units(self, count=12):
        return [
            {"id": "封装单元 1/2", "duration": 6,
             "images": ["图%d" % index for index in range(1, count + 1)]},
            {"id": "封装单元 2/2", "duration": 6,
             "images": ["图%d" % index for index in range(1, count + 1)]},
        ]

    def _run(self, **extra):
        from Agents.workers.seam import run_seam_loop

        def complete(role, messages):
            if role == "critic":
                return json.dumps({"verdict": "accept", "issues": []}, ensure_ascii=False)
            return json.dumps({"seam_ledger": {"entries": [
                {"shot_id": "封装单元 1/2", "d_lock": "none", "start_size": "中景", "end_size": "近景"},
                {"shot_id": "封装单元 2/2", "d_lock": "2", "start_size": "近景", "end_size": "全景"},
            ]}}, ensure_ascii=False)

        units = self._units()
        return run_seam_loop("她把药盒放下。", "## S01\n时长：6", units=units,
                             complete=complete, **extra)

    def test_identity_changes_the_window_the_seam_stage_uses(self):
        blind = self._run()
        routed = self._run(locks={"model": "happywan-45"})
        self.assertEqual(len(blind["feed_units"][0]["images"]), 8, "无身份口径应当是 8")
        self.assertGreater(len(routed["feed_units"][0]["images"]),
                           len(blind["feed_units"][0]["images"]),
                           "带身份必须收到比 8 更宽的窗（读的是包，不是常数）")
        self.assertEqual(len(routed["feed_units"][0]["images"]), 12)
        self.assertEqual(len(routed["seam_ledger"]["entries"][0]["bound_images"]), 12)
        self.assertEqual(len(blind["seam_ledger"]["entries"][0]["bound_images"]), 8)

    def test_wan330_identity_keeps_the_old_window(self):
        """默认那条路线（wan3-30 交付位 8）带不带身份算出来一样：老项目行为一字不变。"""
        blind = self._run()
        routed = self._run(locks={"model": "h3"})
        self.assertEqual([len(row["images"]) for row in routed["feed_units"]],
                         [len(row["images"]) for row in blind["feed_units"]])

    def test_no_identity_call_is_still_the_documented_fallback(self):
        import locks as route_locks
        from end.seam_ledger import reference_quota

        self.assertEqual(route_locks.route_pack_id(locks={"model": "happywan-45"}), "happywan-45")
        self.assertEqual(reference_quota({"model": "happywan-45"}), 20)
        self.assertEqual(reference_quota(None), 8)


if __name__ == "__main__":
    unittest.main()
