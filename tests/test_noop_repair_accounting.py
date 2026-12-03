"""No-op 返修分账 + 失败类兜底直路由（mode-agnostic 共用底座，fast/refine 一致）。

复现并锁定本次修复：
- 无可执行 repair unit 的返修轮（如资产全局填写槽【填写】）不再 increments
  attempts/repairs，只记 pipeline["noop_skips"][stage]，并立即路由该失败类兜底
  （asset 仅填写槽 → _slot_fill_completion，SLOT_FILL_LIMIT 约束不变）。
- 首检即「仅填写槽未填」直接进有界槽位补全，跳过常规空转返修。
- no-op → 兜底 → 仍失败：置 noop_stop，auto_gate_action 有界停门，不无限循环。
- 门文案「已自动改了N次」只认真实返修计数；空转/补全在分账尾注里如实列出。
- auto_gate_action 的 REPAIR_LIMIT 判断只认真实返修（no-op 不导致提前 stop）。
不读 project.mode；真实返修轮（含机械补短语）仍按原口径计数。
"""

import unittest
from unittest.mock import patch

from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


from end.stage_runner import (
    REPAIR_LIMIT,
    SLOT_FILL_LIMIT,
    auto_gate_action,
    execute,
    gate_result,
    patch_asset_phrases,
)
from tests.test_asset_slot_fill import (
    DRAFT_FILLED,
    DRAFT_UNFILLED,
    RAW_UNFILLED,
    SCRIPT,
    SLOT_REPORT,
    _NoModeProject,
    _exhausted_pipeline,
    _folder,
    _locks,
    _project,
    _role_block,
    _roles,
)

GENERIC_REPORT = "机检没过：无法定位可改项"


def _writer(calls, reply):
    def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
        calls.append(brief)
        return dict(reply)
    return writer


def _no_call_writer(brief, *args, **kwargs):
    raise AssertionError("no-op 轮不得调用模型：%s" % brief[:80])


def _chain(outcome, folder, writer, limit=10):
    """Simulate the server auto-chain: rewrite while auto_gate_action says so."""
    steps = 0
    while auto_gate_action(outcome) == "rewrite":
        steps += 1
        if steps > limit:
            raise AssertionError("auto-chain 不收敛（无限空转）")
        pipeline = dict(outcome["progress"]["pipeline"])
        pipeline["action"] = "rewrite"
        pipeline["repair"] = pipeline.get("report") or pipeline.get("repair") or ""
        outcome = execute(_project(pipeline), folder, _locks(), writer, lambda *a, **k: "pack")
    return outcome, steps


class NoopAccountingTest(unittest.TestCase):
    def test_noop_round_does_not_increment_attempts_or_repairs(self):
        # 报告无可定位失败项（无图号、无填写槽标记）→ units 为空 → 原稿返回。
        folder = _folder(SCRIPT, DRAFT_FILLED)
        pipeline = _exhausted_pipeline(report=GENERIC_REPORT, repairs=1)
        with patch("end.stage_runner.check_stage", return_value=(False, GENERIC_REPORT)):
            outcome = execute(
                _project(pipeline), folder, _locks(), _no_call_writer, lambda *a, **k: "pack"
            )
        saved = outcome["progress"]["pipeline"]
        self.assertEqual(saved["repairs"], 1, "no-op 不烧真实返修预算")
        self.assertEqual(saved["noop_skips"], {"asset": 1})
        self.assertNotIn("model_repairs", saved)
        self.assertTrue(saved["noop_stop"], "无兜底可用 → 有界停门信号")
        self.assertFalse(saved["passed"])
        self.assertEqual(outcome["terminal"], "gate")
        self.assertEqual(auto_gate_action(outcome), "stop")
        reply = outcome["message"]["content"]
        self.assertIn("已自动改了1次", reply)
        self.assertNotIn("已自动改了2次", reply)
        self.assertIn("1 轮无可改项", reply)

    def test_noop_slot_only_routes_to_one_bounded_completion_and_passes(self):
        # 中段预算（repairs=1）+ 仅填写槽：旧行为空转烧预算；现在直路由补全。
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        outcome = execute(
            _project(_exhausted_pipeline(repairs=1)),
            folder,
            _locks(),
            _writer(calls, {"image_prompts": DRAFT_FILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1, "只有补全这一次模型调用，常规返修空转不调模型")
        self.assertIn("槽位补全", calls[0])
        saved = outcome["progress"]["pipeline"]
        self.assertTrue(saved["passed"], saved.get("report"))
        self.assertEqual(saved["repairs"], 1, "补全成功也不把空转算成返修")
        self.assertEqual(saved["noop_skips"], {"asset": 1})
        self.assertEqual(saved["slot_fills"], {"asset": SLOT_FILL_LIMIT})
        self.assertEqual(auto_gate_action(outcome), "advance")
        self.assertNotIn("【填写】", (folder / "_内部_" / "assets.md").read_text(encoding="utf-8"))

    def test_noop_fallback_still_failing_is_bounded_not_infinite(self):
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        writer = _writer(calls, {"image_prompts": DRAFT_UNFILLED})
        outcome = execute(
            _project(_exhausted_pipeline(repairs=1)), folder, _locks(), writer, lambda *a, **k: "pack"
        )
        self.assertEqual(len(calls), 1)
        saved = outcome["progress"]["pipeline"]
        self.assertFalse(saved["passed"])
        self.assertTrue(saved["noop_stop"])
        self.assertEqual(saved["repairs"], 1)
        self.assertEqual(saved["noop_skips"], {"asset": 1})
        self.assertEqual(saved["slot_fills"], {"asset": 1})
        self.assertEqual(auto_gate_action(outcome), "stop")
        # 再进一轮：补全预算已耗尽 → 仍是有界停门，不再调模型、不增 repairs。
        again = dict(saved)
        again.update({"action": "rewrite", "repair": SLOT_REPORT, "report": SLOT_REPORT})
        second = execute(_project(again), folder, _locks(), writer, lambda *a, **k: "pack")
        self.assertEqual(len(calls), 1, "SLOT_FILL_LIMIT 约束不变")
        self.assertEqual(second["progress"]["pipeline"]["repairs"], 1)
        self.assertEqual(second["progress"]["pipeline"]["noop_skips"], {"asset": 2})
        self.assertEqual(auto_gate_action(second), "stop")
        # 自动链模拟：从失败门出发最多再走一步就停。
        chained, steps = _chain(second, folder, writer)
        self.assertEqual(steps, 0)
        self.assertEqual(auto_gate_action(chained), "stop")

    def test_real_repair_round_still_counts(self):
        # 缺 16:9 是机械可补的真实返修：不得被误判为 no-op。
        broken = DRAFT_FILLED.replace("16:9\n", "", 1)
        folder = _folder(SCRIPT, broken)
        outcome = execute(
            _project(_exhausted_pipeline(report="FAIL: A1 图1 缺16:9", repairs=1)),
            folder,
            _locks(),
            _no_call_writer,
            lambda *a, **k: "pack",
        )
        saved = outcome["progress"]["pipeline"]
        self.assertTrue(saved["passed"], saved.get("report"))
        self.assertEqual(saved["repairs"], 2, "真实返修轮仍按原口径计数")
        self.assertEqual(saved.get("model_repairs"), 1)
        self.assertNotIn("noop_skips", saved)
        self.assertNotIn("noop_stop", saved)


class FirstCheckDirectRouteTest(unittest.TestCase):
    def _write_pipeline(self):
        return {
            "current": "asset",
            "accepted": ["script"],
            "action": "write",
            "passed": True,
            "only": "",
        }

    def test_first_check_slot_only_goes_straight_to_one_slot_fill(self):
        folder = _folder(SCRIPT, "")
        calls = []

        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            calls.append(brief)
            if "槽位补全" in brief:
                return {"image_prompts": DRAFT_FILLED}
            return {"image_prompts": RAW_UNFILLED}

        outcome = execute(_project(self._write_pipeline()), folder, _locks(), writer, lambda *a, **k: "pack")
        self.assertEqual(len(calls), 2, "首写 + 一次有界补全，没有空转返修轮")
        self.assertIn("任务：资产锁定", calls[0])
        self.assertIn("槽位补全", calls[1])
        saved = outcome["progress"]["pipeline"]
        self.assertTrue(saved["passed"], saved.get("report"))
        self.assertEqual(saved["slot_fills"], {"asset": 1})
        self.assertEqual(saved["repairs"], 1, "首写是真实模型轮，按原口径计 1")
        self.assertNotIn("noop_skips", saved)
        self.assertEqual(auto_gate_action(outcome), "advance")

    def test_first_check_slot_fill_still_failing_falls_back_bounded(self):
        folder = _folder(SCRIPT, "")
        calls = []

        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            calls.append(brief)
            return {"image_prompts": RAW_UNFILLED}

        outcome = execute(_project(self._write_pipeline()), folder, _locks(), writer, lambda *a, **k: "pack")
        self.assertEqual(len(calls), 2)
        saved = outcome["progress"]["pipeline"]
        self.assertFalse(saved["passed"])
        self.assertEqual(saved["slot_fills"], {"asset": 1})
        self.assertEqual(saved["repairs"], 1)
        self.assertEqual(outcome["terminal"], "gate")
        # 原失败路径：自动链再写一轮 → no-op → 补全预算已尽 → 有界停门。
        chained, steps = _chain(outcome, folder, writer)
        self.assertEqual(steps, 1)
        self.assertEqual(len(calls), 2, "后续空转轮不调模型")
        self.assertEqual(auto_gate_action(chained), "stop")
        self.assertEqual(chained["progress"]["pipeline"]["repairs"], 1)
        self.assertEqual(chained["progress"]["pipeline"]["noop_skips"], {"asset": 1})

    def test_first_check_non_slot_failure_does_not_slot_fill(self):
        folder = _folder(SCRIPT, "")
        calls = []

        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            calls.append(brief)
            # 首检失败不是「仅填写槽」：正文写了无图核验声明（硬检失败）。
            return {"image_prompts": RAW_UNFILLED.replace("格1：正面。", "格1：正面。已核验。", 1)}

        outcome = execute(_project(self._write_pipeline()), folder, _locks(), writer, lambda *a, **k: "pack")
        self.assertEqual(len(calls), 1, "非仅填写槽的首检失败不进补全兜底")
        saved = outcome["progress"]["pipeline"]
        self.assertFalse(saved["passed"])
        self.assertNotIn("slot_fills", saved)
        self.assertNotIn("填写槽", saved.get("report") or "")


class HonestCopyAndPolicyTest(unittest.TestCase):
    def test_gate_copy_excludes_noop_from_repair_count(self):
        pipeline = {
            "current": "asset",
            "repairs": 1,
            "noop_skips": {"asset": 2, "storyboard": 5},
            "slot_fills": {"asset": 1},
        }
        outcome = gate_result("asset", False, SLOT_REPORT, pipeline)
        reply = outcome["message"]["content"]
        self.assertIn("已自动改了1次", reply)
        self.assertNotIn("已自动改了2次", reply)
        self.assertNotIn("已自动改了3次", reply)
        self.assertIn("2 轮无可改项", reply)
        self.assertIn("1 次槽位补全", reply)
        # 按阶段分账：别的阶段的空转不算进本门文案。
        self.assertNotIn("5 轮", reply)

    def test_gate_copy_zero_real_repairs_never_claims_changes(self):
        pipeline = {"current": "asset", "repairs": 0, "noop_skips": {"asset": 3}}
        outcome = gate_result("asset", False, GENERIC_REPORT, pipeline)
        reply = outcome["message"]["content"]
        self.assertNotIn("已自动改了", reply)
        self.assertIn("3 轮无可改项", reply)

    def test_gate_copy_without_accounting_is_unchanged(self):
        from end.stage_gates import _gate_copy

        reply, _options = _gate_copy("asset", False, "FAIL", tries=2)
        self.assertIn("已自动改了2次", reply)
        self.assertNotIn("另：", reply)

    def _gate(self, **pipeline):
        base = {
            "current": "asset",
            "passed": False,
            "repairs": 0,
            "report": GENERIC_REPORT,
            "action": "wait",
        }
        base.update(pipeline)
        return {
            "terminal": "gate",
            "progress": {
                "pipeline": base,
                "question": {"id": "asset", "options": ["根据建议修改"]},
            },
        }

    def test_auto_gate_action_noop_does_not_stop_early(self):
        # 真实返修未到上限：即使空转过多轮也不提前 stop。
        self.assertEqual(
            auto_gate_action(self._gate(repairs=REPAIR_LIMIT - 1, noop_skips=9)),
            "rewrite",
        )
        # 真实返修到上限才 stop。
        self.assertEqual(auto_gate_action(self._gate(repairs=REPAIR_LIMIT)), "stop")
        # 空转已路由兜底且仍失败（noop_stop）：有界停门，不是烧预算的提前 stop。
        self.assertEqual(auto_gate_action(self._gate(repairs=0, noop_stop=True)), "stop")
        self.assertEqual(auto_gate_action(self._gate(passed=True, noop_skips=3)), "advance")


class ModeAgnosticTest(unittest.TestCase):
    def test_fast_and_refine_identical_and_never_read_mode(self):
        results = {}
        for mode in ("fast", "refine"):
            folder = _folder(SCRIPT, DRAFT_UNFILLED)
            calls = []
            outcome = execute(
                _project(_exhausted_pipeline(repairs=1), mode=mode),
                folder,
                _locks(),
                _writer(calls, {"image_prompts": DRAFT_FILLED}),
                lambda *a, **k: "pack",
            )
            saved = outcome["progress"]["pipeline"]
            results[mode] = (
                len(calls),
                saved["passed"],
                saved["repairs"],
                saved["noop_skips"],
                saved["slot_fills"],
                (folder / "_内部_" / "assets.md").read_text(encoding="utf-8"),
            )
        self.assertEqual(results["fast"], results["refine"])
        self.assertEqual(results["fast"][0], 1)
        self.assertTrue(results["fast"][1])
        # 对 mode 读操作 fail-closed 的项目仍能走 no-op → 补全。
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        guarded = _NoModeProject(_project(_exhausted_pipeline(repairs=1)))
        outcome = execute(
            guarded, folder, _locks(),
            _writer(calls, {"image_prompts": DRAFT_FILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(outcome["progress"]["pipeline"]["passed"])


if __name__ == "__main__":
    unittest.main()
