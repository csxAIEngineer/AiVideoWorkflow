# -*- coding: utf-8 -*-
"""P2 尾巴：``escalate`` 真的退回 P3 分镜，而不是只把项目停在「已暂停」。

口径见 ``docs/p2-packing-migration.md`` §4.4（L4 = 升级不是失败，是退回正确的阶段）与本轮任务书：

  ① **可执行的路由**：升级之后 ``run_state`` 里同时挂着「退回目标」（``return_to``）与
     「失败明细」（``failures`` / ``items``，带 ``owner=storyboard`` 与 ``fix_hint``），
     出片链当场停在提交之前（``GenerationBlocked(owner="storyboard")`` → ``end/server.py``
     的 ``_hold_technical`` 把 ``pipeline.current`` 写成 ``storyboard``）。
  ② **人话 + 可操作**的停点文案：哪一镜、当前跨度、这条路线的单段上限、建议切成几段。
  ③ **幂等**：同一批失败重复上报不新增 pending、不反复踢回 P3。
  ④ **不静默改稿、不自动重跑**：``spec.json`` 与 ``_内部_/分镜.md`` 一字未动，
     路由里的预算恒为 0（``budget=0`` / ``auto_rerun=False``）。
  ⑤ 层界：``Agents/worker.py`` 不许出现任何静态 ``import end.*``（基线只减不增）。

落点在 ``end/render_loop.py``（暂停语义一侧）：那里本来就是 run_state 与项目闸门的家，
不需要新跨层 import。``Agents/worker.py`` 只搬结构化字段（``packing_escalate_route``）。

纯本地：不起模型、不联网。

    .venv-test/bin/python -m pytest tests/test_p2_escalate.py -q -o addopts= -p no:warnings
"""

import ast
import json
import logging
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from Agents.worker import (  # noqa: E402
    compile_worker,
    decide,
    escalate_revision_note,
    packing_escalate_route,
    route_after_check,
)
from end import render_loop  # noqa: E402
from end.render_loop import (  # noqa: E402
    PACKING_ESCALATE_KEY,
    adjudicate_packing,
    clear_packing_escalate,
    escalate_pause_text,
    load_run_state,
    packing_escalate_block,
    pending_packing_escalate,
    record_packing_escalate,
    run_local_pipeline,
)

# 一镜 40 秒 + 一镜 8 秒：S01 自己就超过 wan3-30 的单段上限 30s，模型怎么切都无解 → L4。
def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


BOARD_ROWS = [40, 8]


def board_of(rows):
    return "\n".join("## S%02d\n时长：%s" % (index, seconds)
                     for index, seconds in enumerate(rows, 1))


def escalate_spec(rows=BOARD_ROWS, total=48):
    return {
        "storyboard": board_of(rows),
        "shots": [{"id": "S%02d" % index, "duration": seconds}
                  for index, seconds in enumerate(rows, 1)],
        "feed": "## 【封装单元 1/2】\nduration: 10\n",
        "cut_plan": {"cuts": [[1], [2]], "seams": ["2"]},
        "locks": {"model": "h3", "duration_seconds": total},
    }


def _quiet():
    """本文件里的升级会打 WARNING；测试不吞异常，只把噪声挪走。"""
    handler = logging.NullHandler()
    logging.getLogger("end.render_loop").addHandler(handler)
    return handler


class EscalateRouteTest(unittest.TestCase):
    """①③｜升级 → run_state 里那一条「退回目标 + 失败明细」，重复上报不新增。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.handler = _quiet()
        self.addCleanup(lambda: logging.getLogger("end.render_loop").removeHandler(self.handler))
        self.spec = escalate_spec()
        self.decision = adjudicate_packing(self.spec, self.work, locks=self.spec["locks"],
                                          repairs_used=3)

    def _state(self):
        return load_run_state(self.work)

    def test_outcome_is_escalate_and_owner_is_storyboard(self):
        self.assertEqual(self.decision["outcome"], "escalate")
        handoff = self.decision["handoff"]
        self.assertEqual(handoff["kind"], "packing_escalate")
        self.assertEqual(handoff["owner"], "storyboard")
        self.assertEqual(handoff["escalate_to"], "storyboard")

    def test_run_state_holds_both_return_target_and_failures(self):
        """不变量：退回目标与失败明细**必须同时**在 run_state 里。"""
        route = self._state()[PACKING_ESCALATE_KEY]
        self.assertEqual(route["return_to"]["stage"], "storyboard")
        self.assertEqual(route["return_to"]["phase"], "P3")
        self.assertEqual(route["owner"], "storyboard")
        self.assertTrue(route["pending"])
        self.assertTrue(route["failures"], "升级必须带着失败明细落盘")
        board = [f for f in route["failures"] if f.get("owner") == "storyboard"]
        self.assertTrue(board)
        self.assertTrue(all(f.get("fix_hint") for f in board), "分镜那一环要拿到可执行的修订")
        # 结构化明细：哪一镜 / 当前跨度 / 单段上限 / 建议段数
        item = route["items"][0]
        self.assertEqual(item["shots"], ["S01"])
        self.assertEqual(item["span_seconds"], 40.0)
        self.assertEqual(item["unit_max"], 30)
        self.assertEqual(item["suggest_parts"], 2)

    def test_second_report_of_the_same_failures_changes_nothing(self):
        """幂等：同一批失败重复裁决 → 记录一字不改，也不会被再踢一次。"""
        before = json.dumps(self._state(), ensure_ascii=False, sort_keys=True)
        again = adjudicate_packing(escalate_spec(), self.work, locks=self.spec["locks"],
                                   repairs_used=3)
        after = json.dumps(self._state(), ensure_ascii=False, sort_keys=True)
        self.assertEqual(before, after, "重复上报改动了 run_state")
        self.assertTrue(again["escalation"].get("duplicate"))
        self.assertEqual(len(pending_packing_escalate(self.work)["failures"]),
                         len(self.decision["escalation"]["failures"]))

    def test_a_different_batch_replaces_instead_of_accumulating(self):
        """换一批失败（改完分镜还是装不下，超上限的换成了另一镜）→ 仍然只有一条 pending。"""
        other = escalate_spec([10, 40], total=50)
        adjudicate_packing(other, self.work, locks=other["locks"], repairs_used=3)
        state = self._state()
        self.assertEqual(sum(1 for key in state if key.startswith("packing_escalate")), 1)
        route = state[PACKING_ESCALATE_KEY]
        self.assertEqual([item["shots"] for item in route["items"]], [["S02"]])
        self.assertIn("镜头 S02", route["reason"])
        self.assertNotIn("S01", route["reason"])

    def test_pause_text_names_shot_span_ceiling_and_parts(self):
        reason = self._state()[PACKING_ESCALATE_KEY]["reason"]
        self.assertIn("S01", reason)
        self.assertIn("40s", reason)
        self.assertIn("30s", reason)
        self.assertIn("拆成 2 段", reason)
        self.assertIn("P3", reason)
        self.assertIn("不会自动重跑", reason)
        self.assertNotIn("Traceback", reason)

    def test_clearing_the_route_is_idempotent(self):
        self.assertEqual(clear_packing_escalate(self.work, "分镜已改"), {})
        self.assertEqual(pending_packing_escalate(self.work), {})
        self.assertFalse(self._state().get("paused"))
        self.assertEqual(clear_packing_escalate(self.work, "再来一次"), {})

    def test_pause_side_writes_only_the_single_route_key(self):
        route = record_packing_escalate(self.work, self.decision["handoff"])
        self.assertEqual(route["fingerprint"],
                         self._state()[PACKING_ESCALATE_KEY]["fingerprint"])
        self.assertEqual(sorted(k for k in self._state() if k.startswith("packing_")),
                         ["packing_escalate", "packing_repair"])


class BoardOwnedRepairAlsoRoutesTest(unittest.TestCase):
    """出片侧没有 L2 返修环：``repair`` 里只要有点名的分镜账，同样退回 P3（不是原地再试）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.handler = _quiet()
        self.addCleanup(lambda: logging.getLogger("end.render_loop").removeHandler(self.handler))

    def test_repairs_used_zero_still_routes_when_the_board_is_the_root(self):
        spec = escalate_spec([40, 8], total=48)
        decision = adjudicate_packing(spec, self.work, locks=spec["locks"], repairs_used=0)
        self.assertEqual(decision["outcome"], "repair")          # P4 那边还有预算
        self.assertTrue(decision["handoff"]["escalate_items"])    # 但账在分镜名下
        self.assertTrue(render_loop.packing_needs_storyboard(decision))
        blocked = packing_escalate_block(decision, work_dir=self.work)
        self.assertEqual(blocked.decision["owner"], "storyboard")
        route = pending_packing_escalate(self.work)
        self.assertEqual(route["return_to"]["stage"], "storyboard")
        self.assertTrue(route["failures"])

    def test_real_shot_ids_survive_instead_of_synthesised_ones(self):
        """镜号是「镜1」这种真 id 时，文案不能自己编一个 S01。"""
        spec = escalate_spec([40, 8], total=48)
        spec["shots"] = [{"id": "镜%d" % index, "duration": seconds}
                         for index, seconds in enumerate([40, 8], 1)]
        spec["storyboard"] = "\n".join("## 镜%d\n时长：%s" % (index, seconds)
                                       for index, seconds in enumerate([40, 8], 1))
        decision = adjudicate_packing(spec, self.work, locks=spec["locks"], repairs_used=3)
        item = decision["handoff"]["escalate_items"][0]
        self.assertEqual(item["shots"], ["镜1"])
        self.assertIn("镜头 镜1", decision["escalation"]["reason"])


class NoSilentRewriteTest(unittest.TestCase):
    """②④｜不改稿、不自动重跑、不给下游重试预算。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.handler = _quiet()
        self.addCleanup(lambda: logging.getLogger("end.render_loop").removeHandler(self.handler))

    def test_route_carries_zero_budget_and_no_auto_rerun(self):
        spec = escalate_spec()
        decision = adjudicate_packing(spec, self.work, locks=spec["locks"], repairs_used=3)
        route = decision["escalation"]
        self.assertEqual(route["budget"], 0)
        self.assertIs(route["auto_rerun"], False)
        self.assertEqual(route["return_to"]["stage"], "storyboard")
        # 不静默改稿：裁决没有动 groups，也没有回写 spec
        self.assertEqual(decision["groups"], [])
        self.assertEqual(spec["cut_plan"]["cuts"], [[1], [2]])

    def test_no_cut_plan_was_written_back_to_disk(self):
        spec = escalate_spec()
        (self.work / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        before = (self.work / "spec.json").read_text(encoding="utf-8")
        adjudicate_packing(spec, self.work, locks=spec["locks"], repairs_used=3)
        self.assertEqual((self.work / "spec.json").read_text(encoding="utf-8"), before)

    def test_pause_text_does_not_pretend_a_retry_is_coming(self):
        handoff = {"kind": "packing_escalate", "outcome": "escalate", "owner": "storyboard",
                   "escalate_to": "storyboard", "pack_id": "happywan-45", "unit_max": 15,
                   "failures": [{"owner": "storyboard", "code": "EXT-PACK-01",
                                 "scope": "封装单元 1/3 · 镜头 3-3",
                                 "message": "镜头 S03 单镜 46s 就超过本路线单段上限 15s",
                                 "fix_hint": "回分镜把这一镜拆成 4 段（每段 ≤ 15s）"}],
                   "escalate_items": [{"code": "EXT-PACK-01", "scope": "封装单元 1/3 · 镜头 3-3",
                                       "shots": ["S03"], "span_seconds": 46.0, "unit_max": 15,
                                       "suggest_parts": 4,
                                       "fix_hint": "回分镜把这一镜拆成 4 段（每段 ≤ 15s）"}]}
        text = escalate_pause_text(handoff)
        self.assertIn("镜头 S03：46s 装不进单段上限 15s → 拆成 4 段（每段 ≤ 15s）", text)
        self.assertIn("退回 P3 分镜", text)
        for token in ("重试", "再发一次", "已自动"):
            self.assertNotIn(token, text)


class RenderChainRoutesBackTest(unittest.TestCase):
    """①｜出片链当场停住：一次提交都不发，停点带 owner=storyboard。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.handler = _quiet()
        self.addCleanup(lambda: logging.getLogger("end.render_loop").removeHandler(self.handler))

    class _NoSubmitCR(object):
        def __init__(self):
            self.submits = []

        def submit_video(self, *args, **kwargs):
            self.submits.append(kwargs)
            raise AssertionError("升级之后不该发出任何一发视频")

    class _NoSubmitICreat(object):
        def __init__(self):
            self.submits = []

        def submit_image(self, *args, **kwargs):
            self.submits.append(kwargs)
            raise AssertionError("升级之后不该发出任何一发生图")

    def test_render_raises_a_storyboard_hold_before_any_submit(self):
        from end.script_review import GenerationBlocked

        spec = escalate_spec()
        cr, icreat = self._NoSubmitCR(), self._NoSubmitICreat()
        with self.assertRaises(GenerationBlocked) as box:
            run_local_pipeline(spec, self.work, icreat=icreat, cr=cr,
                               sleeper=lambda _s: None, project_id="escalate-case")
        decision = box.exception.decision
        self.assertEqual(decision["owner"], "storyboard")
        self.assertIn("S01", str(box.exception))
        self.assertIn("拆成 2 段", str(box.exception))
        self.assertEqual(cr.submits, [])
        self.assertEqual(icreat.submits, [])
        route = decision["packing_escalate"]
        self.assertEqual(route["return_to"]["stage"], "storyboard")
        self.assertTrue(route["failures"])
        self.assertIs(route["auto_rerun"], False)

    def test_the_hold_is_idempotent_across_render_attempts(self):
        from end.script_review import GenerationBlocked

        for _round in range(3):                     # 用户点「再出一次」三次，也只挂一条
            with self.assertRaises(GenerationBlocked):
                run_local_pipeline(escalate_spec(), self.work,
                                   icreat=self._NoSubmitICreat(), cr=self._NoSubmitCR(),
                                   sleeper=lambda _s: None, project_id="escalate-case")
        state = load_run_state(self.work)
        self.assertEqual(sum(1 for key in state if key.startswith("packing_escalate")), 1)
        self.assertEqual(state["paused_by"], "packing_escalate")
        self.assertIn("退回 P3 分镜", state["pause_reason"])

    def test_feed_owned_repair_does_not_route_back_to_p3(self):
        """``repair`` 且失败都在封装层名下：那是 L2 的账，不挂 pending、不暂停、不改 pipeline。"""
        spec = escalate_spec([6, 7, 5, 9, 8, 5], total=40)
        spec["cut_plan"] = {"cuts": [[1, 5], [6, 6]], "seams": ["2"]}
        decision = adjudicate_packing(spec, self.work, locks=spec["locks"], repairs_used=0)
        self.assertEqual(decision["outcome"], "repair")
        self.assertEqual(decision["handoff"]["owner"], "feed")
        self.assertEqual(decision["handoff"]["escalate_items"], [])
        self.assertEqual(pending_packing_escalate(self.work), {})
        self.assertFalse(load_run_state(self.work).get("paused"))

    def test_block_helper_works_without_a_folder(self):
        decision = adjudicate_packing(escalate_spec(), None,
                                      locks=escalate_spec()["locks"], repairs_used=3)
        blocked = packing_escalate_block(decision)
        self.assertEqual(blocked.decision["owner"], "storyboard")
        self.assertIn("拆成 2 段", str(blocked))
        self.assertEqual(pending_packing_escalate(self.work), {})


class WorkerHaltCarriesRouteTest(unittest.TestCase):
    """⑤｜``Agents/worker.py`` 一侧：停下来时带着结构化路由，而且不新增跨层 import。"""

    def _report(self, **extra):
        handoff = {
            "kind": "packing_escalate", "outcome": "escalate", "owner": "storyboard",
            "escalate_to": "storyboard", "budget": 3, "repairs_used": 3, "pack_id": "happywan-45",
            "unit_max": 15,
            "failures": [{"owner": "storyboard", "code": "EXT-PACK-01",
                          "scope": "封装单元 1/3 · 镜头 3-3", "message": "镜头 S03 单镜 46s",
                          "fix_hint": "回分镜把这一镜拆成 4 段（每段 ≤ 15s）", "line": "FAIL"}],
            "reason": "[storyboard] EXT-PACK-01：镜头 S03 单镜 46s",
            "escalate_items": [{"code": "EXT-PACK-01", "scope": "封装单元 1/3 · 镜头 3-3",
                                "shots": ["S03"], "span_seconds": 46.0, "unit_max": 15,
                                "suggest_parts": 4, "message": "镜头 S03 单镜 46s",
                                "fix_hint": "回分镜把这一镜拆成 4 段（每段 ≤ 15s）"}],
        }
        handoff.update(extra)
        return {"ok": False, "errors": ["FAIL EXT-PACK-01"], "warnings": [], "fatal": "",
                "needs_human": False, "packing_repair": handoff}

    def test_halt_reason_and_route_target_agree(self):
        report = self._report()
        self.assertEqual(decide({"attempt": 0, "max_attempts": 9}, report),
                         ("fail", "packing_escalate"))
        route = packing_escalate_route(report)
        self.assertEqual(route["return_to"], {"kind": "stage", "stage": "storyboard", "phase": "P3"})
        self.assertEqual(route["budget"], 0)
        self.assertIs(route["auto_rerun"], False)
        self.assertEqual(route["items"][0]["shots"], ["S03"])   # 明细原样搬过来
        self.assertEqual(route["unit_max"], 15)
        self.assertTrue(route["fix_hints"])
        self.assertEqual(len(route["failures"]), 1)

    def test_route_is_empty_for_every_other_outcome(self):
        for report in ({"ok": True}, {"ok": False, "needs_human": True},
                       {"ok": False, "fatal": "boom"},
                       # 还在返修预算内的 repair：那是封装层自己的账，不许退回上游
                       {"ok": False, "packing": {"outcome": "repair", "budget": 1, "failures": []}},
                       {"ok": False, "packing": {"outcome": "model"}}):
            self.assertEqual(packing_escalate_route(report), {})

    def test_flattened_failures_still_name_the_shot(self):
        """明细缺位时（P4 那份只带 outcome 的 packing）退回目标与修订仍然齐。"""
        report = self._report()
        report["packing_repair"].pop("escalate_items")
        route = packing_escalate_route(report)
        self.assertEqual(route["return_to"]["stage"], "storyboard")
        self.assertEqual(route["items"][0]["scope"], "封装单元 1/3 · 镜头 3-3")
        self.assertIn("镜头 3-3", escalate_revision_note(report))

    def test_compiled_loop_halts_once_and_reports_the_route(self):
        class FeedState(dict):
            pass

        calls = []

        def generate(state):
            calls.append(int(state.get("attempt") or 0) + 1)
            return {"attempt": int(state.get("attempt") or 0) + 1}

        report = self._report()

        def machine_check(state):
            status, reason = decide(state, report)
            return {"machine_report": report, "status": status, "stop_reason": reason,
                    "passed": status == "pass"}

        app = compile_worker(FeedState, generate, lambda _s: {}, machine_check)
        out = app.invoke({"attempt": 0, "max_attempts": 9, "machine_report": {}},
                         config={"recursion_limit": 20})
        self.assertEqual(len(calls), 1, "升级之后不再 ping-pong：%s" % calls)
        self.assertEqual(out["stop_reason"], "packing_escalate")
        self.assertEqual(route_after_check({"machine_report": report, "attempt": 0}), "halt")

    def test_result_payload_carries_the_route_for_the_upstream_stage(self):
        from Agents.worker import result_from_state

        report = self._report()
        state = {"stage": "feed", "task": "t", "source": "s", "draft": "d", "attempt": 1,
                 "max_attempts": 3, "model": "m", "critic_report": {}, "machine_report": report,
                 "history": [], "status": "fail", "stop_reason": "packing_escalate",
                 "passed": False, "generator_note": "", "error": ""}
        payload = result_from_state(state, draft_key="feed")
        self.assertEqual(payload["packing_route"]["return_to"]["stage"], "storyboard")
        self.assertEqual(payload["packing_route"]["budget"], 0)

    def test_storyboard_brief_names_the_shot_and_the_split(self):
        note = escalate_revision_note(self._report())
        self.assertIn("退回 P3 分镜", note)
        self.assertIn("46s 装不进单段上限 15s → 拆成 4 段（每段 ≤ 15s）", note)
        self.assertIn("回分镜把这一镜拆成 4 段（每段 ≤ 15s）", note)

    def test_worker_module_still_has_no_static_end_import(self):
        """层界守卫（``tests/import_baseline.json`` 只减不增）：本文件的改动没引入 ``import end.*``。"""
        tree = ast.parse((ROOT / "Agents" / "worker.py").read_text(encoding="utf-8"))
        targets = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                targets.append(node.module)
        self.assertEqual([name for name in targets if name.split(".")[0] == "end"], [],
                         "Agents/worker.py 里出现了新的静态 end.* import")


if __name__ == "__main__":
    unittest.main()
