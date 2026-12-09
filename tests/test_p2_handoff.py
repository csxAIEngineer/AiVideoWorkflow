# -*- coding: utf-8 -*-
"""P2 收尾对接：封装层的路线交接在 ``Agents/worker.py`` 侧**真的有消费者**。

口径见 ``docs/p2-packing-migration.md`` §4.4 / §7.2 与本轮任务书：

  ① ``kind=packing_escalate`` → ``decide`` 直接 fail（reason=``packing_escalate``），
     循环**不再进 generate**：单镜超上限是分镜侧的事，封装层重写多少遍都修不出来。
  ② ``kind=packing_repair`` → 返修预算取包给的 ``budget``（``packing.max_repair[mode]``：
     fast=1 / refine=3），已用次数取 ``repairs_used``；花完就 fail（``packing_budget_exhausted``）。
  ③ 报告里没有 packing 键时，``decide`` 与改动前**逐格相同**（ok / needs_human / fatal /
     attempt>=budget 四类 + ``default_max``，拿一份旧实现当参照跑满网格）。
  ④ 资产简报的出镜说明复用 ``locks.route_lock_line``：选了包写包 label，认不出写「未选定」，
     任何情况下都不回落厂商名（标签泄漏的最后一处）。

两种键名都钉：``end/render_loop.packing_handoff`` 落 ``run_state.packing_repair``（带 ``kind``），
``Agents/workers/feed/plan.py`` 把同等信息挂在机检报告的 ``packing`` 上（只有 ``outcome``）。

纯本地：不起模型、不联网、不落盘。

    .venv-test/bin/python -m pytest tests/test_p2_handoff.py -q -o addopts= -p no:warnings
"""

import inspect
import os
import sys
import unittest
from typing import TypedDict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Agents.worker import (  # noqa: E402
    DEFAULT_MAX_ATTEMPTS,
    compile_worker,
    decide,
    packing_route_handoff,
    packing_route_kind,
    route_after_check,
)
from Agents.workers.asset import format_locks  # noqa: E402

VENDOR_TOKENS = ("MiniMax", "minimax", "万相", "即梦", "Seedance", "seedance", "H3", "h3", "海螺")

# 与现网 locks.json 同形：route 既可能是 {pack: …} 也可能是裸串（_route_identity 两种都认）。
HAPPYWAN = {"model": "h3", "route": {"pack": "happywan-45"}, "track": "1", "source": "1",
            "aspect": "9:16", "duration_seconds": 45, "material_mode": "M2",
            "style_look": "冷调 · 玻璃幕墙", "combat": "R2"}
NO_ROUTE = {"track": "1", "source": "1", "aspect": "9:16", "duration_seconds": 45,
            "material_mode": "M1", "combat": "none"}


def handoff(kind="", outcome="", budget=1, repairs_used=0, owner="feed", **extra):
    """``end/render_loop.packing_handoff`` 的最小可用形状（多余的键按真结构带上）。"""
    data = {
        "owner": owner,
        "codes": ["PACK-03"],
        "failures": [{"owner": owner, "code": "PACK-03", "message": "单元超过单段上限",
                      "scope": "unit", "fix_hint": "按切点分段", "line": "FAIL PACK-03"}],
        "brief": "单元划分不合法", "reason": "unit 32s > 30s", "pack_id": "wan3-30",
        "cuts": [[0, 32]], "seams": [], "groups": [[1, 2, 3]], "packing": {},
    }
    if kind:
        data["kind"] = kind
    if outcome:
        data["outcome"] = outcome
    data["budget"] = budget
    data["repairs_used"] = repairs_used
    data.update(extra)
    return data


def report(**kwargs):
    """一份「机检没过」的报告，可选挂上路线交接。"""
    data = {"ok": False, "fatal": "", "exit_code": 1, "errors": ["FAIL PACK-03"],
            "warnings": [], "stats": {}, "blocks": 0, "report": "FAIL", "needs_human": False}
    data.update(kwargs)
    return data


class LegacyDecideTest(unittest.TestCase):
    """③｜没有 packing 键 = 逐格相同（参照实现就是改动前那七行）。"""

    @staticmethod
    def legacy(state, rpt, default_max=DEFAULT_MAX_ATTEMPTS):
        rpt = rpt or {}
        if rpt.get("ok"):
            return "pass", "machine_check_pass"
        if rpt.get("needs_human"):
            return "fail", "needs_human"
        if rpt.get("fatal"):
            return "fail", str(rpt.get("fatal"))
        attempt = int(state.get("attempt") or 0)
        budget = int(state.get("max_attempts") or default_max)
        if attempt >= budget:
            return "fail", "budget_exhausted"
        return "running", ""

    def test_no_packing_keys_matches_the_old_function_cell_by_cell(self):
        shapes = (
            report(ok=True, needs_human=True, fatal="boom"),   # ok 仍然最优先
            report(needs_human=True, fatal="boom"),            # needs_human 次之
            report(fatal="boom"),                              # fatal 第三
            report(),                                          # 只有 errors
            {"ok": True},
            {},
            None,
        )
        states = ({"attempt": 0, "max_attempts": 3}, {"attempt": 1, "max_attempts": 1},
                  {"attempt": 2, "max_attempts": 3}, {"attempt": 3, "max_attempts": 3},
                  {"attempt": 4, "max_attempts": 0}, {"attempt": 1}, {})
        for index, rpt in enumerate(shapes):
            for state in states:
                for default_max in (1, 3, DEFAULT_MAX_ATTEMPTS):
                    with self.subTest(shape=index, state=state, default_max=default_max):
                        self.assertEqual(decide(state, rpt, default_max=default_max),
                                         self.legacy(state, rpt, default_max))

    def test_adopted_packing_record_does_not_change_the_verdict(self):
        # run_state.packing 那份留痕（record_packing：只有 source/repairs_used/reason）
        # 与 outcome=model 的采纳记录都**不是**返修交接，必须继续走原有分支。
        for entry in ({"source": "model", "repairs_used": 0, "reason": ""},
                      handoff(outcome="model", budget=3, repairs_used=0),
                      handoff(outcome="dp_fallback", budget=3, repairs_used=9),
                      handoff(outcome="route_dp", budget=1, repairs_used=5)):
            with self.subTest(entry=sorted(entry)):
                self.assertEqual(decide({"attempt": 1, "max_attempts": 3}, report(packing=entry)),
                                 ("running", ""))
                self.assertEqual(decide({"attempt": 3, "max_attempts": 3}, report(packing=entry)),
                                 ("fail", "budget_exhausted"))

    def test_garbage_budget_falls_back_to_the_layer_counter(self):
        for value in (0, None, "", "abc", -1):
            with self.subTest(value=value):
                state = {"attempt": 1, "max_attempts": 3}
                self.assertEqual(decide(state, report(packing_repair=handoff(
                    kind="packing_repair", budget=value, repairs_used=0))), ("running", ""))
                self.assertEqual(decide({"attempt": 3, "max_attempts": 3}, report(packing_repair=handoff(
                    kind="packing_repair", budget=value, repairs_used=0))), ("fail", "budget_exhausted"))


class DecideEscalateTest(unittest.TestCase):
    """①｜升级 = 立刻停，两种键名都要认。"""

    def test_escalate_stops_under_both_key_names(self):
        for key in ("packing_repair", "packing"):
            for payload in (handoff(kind="packing_escalate", owner="storyboard", budget=3,
                                    repairs_used=0),
                            handoff(outcome="escalate", owner="storyboard", budget=3,
                                    repairs_used=0)):
                with self.subTest(key=key, has_kind=bool(payload.get("kind"))):
                    self.assertEqual(decide({"attempt": 1, "max_attempts": 3}, report(**{key: payload})),
                                     ("fail", "packing_escalate"))

    def test_escalate_beats_the_layer_budget_and_never_says_running(self):
        # 烧完 attempt 也好、max_attempts 很大也好：结论不变，reason 就是 packing_escalate。
        for state in ({"attempt": 0, "max_attempts": 9}, {"attempt": 1, "max_attempts": 1},
                      {"attempt": 7, "max_attempts": 3}, {}):
            with self.subTest(state=state):
                status, reason = decide(state, report(packing_repair=handoff(
                    kind="packing_escalate", budget=3, repairs_used=0)))
                self.assertEqual(status, "fail")
                self.assertNotEqual(status, "running")
                self.assertEqual(reason, "packing_escalate")

    def test_ok_and_needs_human_and_fatal_still_win(self):
        escalate = handoff(kind="packing_escalate", budget=3, repairs_used=0)
        self.assertEqual(decide({"attempt": 1}, report(ok=True, errors=[], packing_repair=escalate)),
                         ("pass", "machine_check_pass"))
        self.assertEqual(decide({"attempt": 1}, report(needs_human=True, packing_repair=escalate)),
                         ("fail", "needs_human"))
        self.assertEqual(decide({"attempt": 1}, report(fatal="checker_unavailable",
                                                       packing_repair=escalate)),
                         ("fail", "checker_unavailable"))

    def test_route_after_check_halts(self):
        state = {"attempt": 1, "max_attempts": 3,
                 "machine_report": report(packing_repair=handoff(kind="packing_escalate",
                                                                  budget=3, repairs_used=0))}
        self.assertEqual(route_after_check(state), "halt")

    def test_helpers_read_both_key_names(self):
        self.assertEqual(packing_route_handoff(report(packing=handoff(outcome="repair"))),
                         report(packing=handoff(outcome="repair"))["packing"])
        self.assertEqual(packing_route_handoff(report()), {})
        self.assertEqual(packing_route_kind({"outcome": "model"}), "")
        self.assertEqual(packing_route_kind({"source": "model", "repairs_used": 1}), "")
        both = report(packing_repair=handoff(kind="packing_escalate"),
                      packing=handoff(kind="packing_repair"))
        self.assertEqual(packing_route_kind(packing_route_handoff(both)), "packing_escalate")


class DecideRepairBudgetTest(unittest.TestCase):
    """②｜返修预算由包说话：fast=1 一轮就咬人，refine=3 给三张。"""

    def test_used_up_fails_and_room_runs(self):
        for budget, used, expected in ((1, 1, ("fail", "packing_budget_exhausted")),
                                       (1, 0, ("running", "")),
                                       (1, 2, ("fail", "packing_budget_exhausted")),
                                       (3, 2, ("running", "")),
                                       (3, 3, ("fail", "packing_budget_exhausted"))):
            with self.subTest(budget=budget, repairs_used=used):
                for key in ("packing_repair", "packing"):
                    payload = handoff(kind="packing_repair", outcome="repair", budget=budget,
                                      repairs_used=used)
                    self.assertEqual(decide({"attempt": used + 1, "max_attempts": 9},
                                            report(**{key: payload})), expected)

    def test_layer_budget_cannot_outrun_the_pack_budget(self):
        # 旧行为：max_attempts=9 时这一轮还会 generate。包只给 1 次返修 → 现在必须停。
        state = {"attempt": 1, "max_attempts": 9}
        self.assertEqual(decide(state, report(packing_repair=handoff(kind="packing_repair",
                                                                    budget=1, repairs_used=1))),
                         ("fail", "packing_budget_exhausted"))
        self.assertEqual(route_after_check({"attempt": 1, "max_attempts": 9, "machine_report":
                                           report(packing_repair=handoff(kind="packing_repair",
                                                                         budget=1, repairs_used=1))}),
                         "halt")

    def test_string_numbers_from_json_are_counted(self):
        self.assertEqual(decide({"attempt": 1}, report(packing=handoff(
            outcome="repair", budget="1", repairs_used="1"))), ("fail", "packing_budget_exhausted"))


class LoopHaltsTest(unittest.TestCase):
    """交接真的接上循环线：generate 不再被反复叫醒。"""

    class FeedLike(TypedDict, total=False):
        attempt: int
        max_attempts: int
        machine_report: dict
        status: str
        stop_reason: str
        passed: bool

    def _app(self, reports, calls):
        def generate(state):
            calls.append(int(state.get("attempt") or 0) + 1)
            return {"attempt": int(state.get("attempt") or 0) + 1}

        def critique(_state):
            return {}

        def machine_check(state):
            produced = reports[min(int(state.get("attempt") or 1), len(reports)) - 1]
            status, reason = decide(state, produced)
            return {"machine_report": produced, "status": status, "stop_reason": reason,
                    "passed": status == "pass"}

        return compile_worker(self.FeedLike, generate, critique, machine_check)

    def test_escalate_runs_generate_once(self):
        calls = []
        app = self._app([report(packing_repair=handoff(kind="packing_escalate", owner="storyboard",
                                                       budget=3, repairs_used=0))], calls)
        out = app.invoke({"attempt": 0, "max_attempts": 3, "machine_report": {}},
                         config={"recursion_limit": 20})
        self.assertEqual(len(calls), 1, "升级之后不该再 ping-pong：%s" % calls)
        self.assertEqual(out.get("status"), "fail")
        self.assertEqual(out.get("stop_reason"), "packing_escalate")
        self.assertFalse(out.get("passed"))

    def test_fast_budget_allows_exactly_one_repair(self):
        calls = []
        reports = [report(packing=handoff(outcome="repair", budget=1, repairs_used=0)),
                   report(packing=handoff(outcome="repair", budget=1, repairs_used=1))]
        app = self._app(reports, calls)
        out = app.invoke({"attempt": 0, "max_attempts": 9, "machine_report": {}},
                         config={"recursion_limit": 40})
        self.assertEqual(calls, [1, 2], "fast 档 = 一轮返修：%s" % calls)
        self.assertEqual(out.get("status"), "fail")
        self.assertEqual(out.get("stop_reason"), "packing_budget_exhausted")


class AssetBriefRouteLineTest(unittest.TestCase):
    """④｜资产简报与 ``locks.lock_brief`` 同一口径，且不再有厂商名回落。"""

    def test_chosen_pack_is_written_as_the_pack_label(self):
        brief = format_locks(HAPPYWAN)
        self.assertIn("出镜路线：", brief)
        self.assertIn("HappyWan", brief)
        self.assertNotIn("MiniMax", brief)
        self.assertNotIn("出镜：", brief)

    def test_unselected_pack_says_unselected_and_names_no_vendor(self):
        brief = format_locks(NO_ROUTE)
        self.assertIn("出镜路线：未选定", brief)
        for token in VENDOR_TOKENS:
            self.assertNotIn(token, brief, "未选路线的简报里还有 %r" % token)

    def test_legacy_h3_lock_alone_is_not_translated_back_to_a_vendor(self):
        brief = format_locks({"model": "h3", "track": "1", "duration_seconds": 30})
        self.assertNotIn("MiniMax", brief)
        self.assertNotIn("H3", brief)
        self.assertIn("出镜路线：", brief)

    def test_source_holds_no_vendor_literal(self):
        src = inspect.getsource(format_locks)
        for token in ("MiniMax", "海螺", "万相", "即梦"):
            self.assertNotIn(token, src, "format_locks 里还写着厂商名 %r" % token)
        self.assertIn("route_lock_line", src, "没有复用 locks 的构造器 = 又自己拼了一份")



class PackingAttemptCeilingTest(unittest.TestCase):
    """``repairs_used`` 漏累加时的独立天花板（防一路 generate 到 recursion_limit）。"""

    def test_ceiling_stops_a_runaway_repair_loop(self):
        handoff = {"kind": "packing_repair", "budget": 1, "repairs_used": 0}
        report = {"ok": False, "packing": handoff}
        # 账本没动（repairs_used 恒 0）——正常语义下会永远 running；天花板必须把它停住。
        self.assertEqual(("running", ""), decide({"attempt": 0}, report))
        self.assertEqual(("running", ""), decide({"attempt": 1}, report), "留一格时序余量")
        self.assertEqual(("fail", "packing_attempt_ceiling"), decide({"attempt": 2}, report))
        self.assertEqual(("fail", "packing_attempt_ceiling"), decide({"attempt": 9}, report))

    def test_ceiling_does_not_preempt_the_real_ledger(self):
        """账本自己说花完时，报的是 budget_exhausted，不是天花板。"""
        report = {"ok": False, "packing": {"kind": "packing_repair", "budget": 3, "repairs_used": 3}}
        self.assertEqual(("fail", "packing_budget_exhausted"), decide({"attempt": 1}, report))

if __name__ == "__main__":
    unittest.main()
